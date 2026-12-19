"""Act-scoped reversible operations in existing immutable version tables."""
import json
from uuid import uuid4
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from .database import now
from .decision_versions import head
from .statement_domain import canonical,digest,statement_key,metrics
from .statement_access import require_owner,capabilities
class Mutation(BaseModel):
    model_config=ConfigDict(extra='forbid')
    operationId:str=Field(pattern=r'^[a-f0-9]{32}$')
    expectedRevision:str=Field(pattern=r'^[a-f0-9]{64}$')
    scope:str=Field(default='statement',pattern=r'^(row|statement)$')
    recordId:str|None=None
def operations(con):
    deleted={};restored=set()
    for r in con.execute('select summary_json from decision_versions order by created_at,id'):
        s=json.loads(r[0])
        if s.get('kind')=='statement-delete':deleted[s['operation']]=s
        if s.get('kind')=='statement-restore':restored.add(s['restoresOperation'])
    return {k:v for k,v in deleted.items() if k not in restored}
def same_position(a,b):
    from .decision_import import FIELDS
    from .statement_domain import FINANCE,amount
    def values(r):
        return [amount(r.get(k),k) if k in FINANCE else r.get(k) for k in FIELDS if k not in ('sourceId','site','date','document')]
    return values(a)==values(b)
def tombstone_match(con,site,row,opened=None):
    key=statement_key(site,row.get('date'),row.get('document'))
    for op in (operations(con) if opened is None else opened).values():
        if op['statementId']!=key:continue
        if op['scope']=='statement':return op
        for item in op['items']:
            old=item['data']
            if (row.get('sourceId') and row['sourceId'] in item.get('sourceAliases',[old.get('sourceId')])) or same_position(row,old):
                return op
    return None
def historical_rows(con,site=''):
    rows=[]
    for raw in con.execute("select d.*,e.document_id from decision_records d join decision_entries e on e.record_id=d.id where (?='' or d.site_id=?)",(site,site)):
        r=dict(raw);r['data']=json.loads(r['data'])
        r['statementId']=statement_key(r['site_id'],r['data'].get('date'),r['data'].get('document'));rows.append(r)
    return rows
def mutate(db,actor,ident,body,restore=False):
    from .writeoff_statements import lock,transaction_rows,revision
    op=digest(['statement-lifecycle',actor['id'],body.operationId])
    request=digest({'id':ident,'restore':restore,**body.model_dump()})
    with db.connect(actor) as con:
        lock(db,con);require_owner(db,actor,con)
        replay=con.execute('select raw_json from imports where hash=?',(op,)).fetchone()
        if replay:
            saved=json.loads(replay[0])
            if saved.get('requestHash')!=request:raise HTTPException(409,'Идентификатор отправки уже использован')
            return {**saved['result'],'duplicate':True}
        opened=operations(con);active=transaction_rows(con)
        if restore:
            old=opened.get(ident)
            if not old:raise HTTPException(409,'Операция уже восстановлена или не найдена')
            key=old['statementId'];scope=old['scope'];items=old['items']
            if body.expectedRevision!=digest(old):raise HTTPException(409,'Состояние удалённой операции изменилось')
            current=[r for r in active if r['statementId']==key]
            if scope=='statement' and current:raise HTTPException(409,'Действующая ведомость уже существует')
            if any(o['statementId']==key and o['scope']=='statement' and o['operation']!=ident for o in opened.values()):
                raise HTTPException(409,'Сначала восстановите ведомость')
            for item in items:
                data=item['data']
                if any((r.get('_lineage') and r.get('_lineage')==data.get('_lineage')) or
                  (r.get('sourceId') and r.get('sourceId')==data.get('sourceId')) for r in current):
                    raise HTTPException(409,'Позиция уже существует; восстановление отменено')
            summary={'kind':'statement-restore','operation':op,'restoresOperation':ident,'statementId':key,'items':items,'actor':actor['id'],'at':now()}
        else:
            key=ident;scope=body.scope
            current=[r for r in active if r['statementId']==key]
            if not current or body.expectedRevision!=revision(current):raise HTTPException(409,'Ведомость изменилась; обновите данные')
            if scope=='row':
                if len(current)==1:raise HTTPException(409,{'message':'Последняя строка: подтвердите удаление ведомости','lastRow':True})
                selected=[r for r in current if r['id']==body.recordId]
                if not selected:raise HTTPException(409,'Позиция устарела')
            else:
                if body.recordId:raise HTTPException(422,'Удаление ведомости не принимает отдельную позицию')
                selected=current
            ids={r['id'] for r in selected};history=historical_rows(con)
            items=[r for r in history if r['id'] in ids]
            for item in items:
                family={item['id']}
                if item['data'].get('_lineage'):family.update(r['id'] for r in history if r['data'].get('_lineage')==item['data']['_lineage'])
                aliases={item['data'].get('sourceId')}
                for raw in con.execute('select raw_json from imports'):
                    for claim in json.loads(raw[0]).get('statementClaims',[]):
                        if claim['id'] in family:aliases.add(claim.get('sourceId'))
                item['sourceAliases']=sorted(a for a in aliases if a)
            summary={'kind':'statement-delete','operation':op,'statementId':key,'scope':scope,'items':items,'actor':actor['id'],'at':now()}
        result={'id':key,'operation':op,'scope':scope,'duplicate':False}
        if db.backend=='postgresql':
            docs=len({r['document_id'] for r in items})
            db.check_capacity(con,len(canonical(summary).encode())*max(1,docs)*3+65536)
        con.execute('insert into imports values(?,?,?,?)',(op,actor['id'],canonical({'kind':summary['kind'],'requestHash':request,'result':result}),now()))
        groups={}
        for item in items:groups.setdefault(item['document_id'],[]).append(item)
        for document,part in groups.items():
            previous=head(con,document);v=digest([op,document])
            con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                (v,document,previous['number']+1,previous['id'],previous['site_id'],actor['id'],now(),'partial',
                 'Восстановление' if restore else 'Удаление из действующих данных',op,canonical(summary),v))
            for index,item in enumerate(part,1):
                if not restore:con.execute('insert into decision_retirements values(?,?,?)',(item['id'],v,item['site_id']))
                else:
                    data={**item['data'],'_restoresId':item['id'],'_restoreOperation':ident};rid=uuid4().hex
                    con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',(rid,op,op,'Восстановление '+document,index,item['site_id'],actor['id'],canonical(data)))
                    con.execute('insert into decision_entries values(?,?,?,?,?)',(rid,document,v,item['site_id'],None))
    return result
def list_deleted(db,actor,site='',ident=None):
    with db.connect(actor) as con:
        visible={r['statementId'] for r in historical_rows(con,site)};rows=[]
        for op in operations(con).values():
            if op['statementId'] not in visible or ident and op['statementId']!=ident:continue
            first=op['items'][0]['data']
            rows.append({'operation':op['operation'],'id':op['statementId'],'scope':op['scope'],'siteId':op['items'][0]['site_id'],
              'siteName':first.get('site'),'date':first['date'],'document':first['document'],'rowCount':len(op['items']),
              'revision':digest(op),'at':op['at'],'actor':op['actor'],'metrics':metrics([r['data'] for r in op['items']])})
        return {'rows':sorted(rows,key=lambda r:r['at'],reverse=True),'owner':capabilities(db,actor,con)['owner']}
def install(app,db,auth):
    def actor(request,write=False):
        u=auth(request,write)
        from .writeoff_release import enabled
        if not enabled() or u['role'] not in ('manager','inspector'):raise HTTPException(403,'Раздел недоступен')
        return u
    @app.get('/api/writeoff-statements/capabilities')
    def caps(request:Request):return capabilities(db,actor(request))
    @app.get('/api/writeoff-statements/deleted')
    def deleted(request:Request,site:str=''):return list_deleted(db,actor(request),site)
    @app.post('/api/writeoff-statements/{ident}/remove')
    def remove(ident:str,body:Mutation,request:Request):return mutate(db,actor(request,True),ident,body)
    @app.post('/api/writeoff-statements/deleted/{operation}/restore')
    def restore(operation:str,body:Mutation,request:Request):return mutate(db,actor(request,True),operation,body,True)
