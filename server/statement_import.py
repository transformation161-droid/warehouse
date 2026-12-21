"""Reconcile each act independently using the existing immutable v4 version tables."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from .database import now
from .decision_import import read_meta, write_meta, actor_for, FIELDS
from .decision_versions import ACTIVE
from .statement_domain import canonical, digest, statement_key, FINANCE, amount, calendar_period
from .writeoff_statements import transaction_rows, revision, lock, authorized, write_version

def core(row):
    result = {}
    for key in (*FIELDS, 'reportPeriod'):
        if key in ('sourceId','site'):
            continue
        value = calendar_period(row.get('date')) if key=='reportPeriod' else row.get(key)
        if key == 'document' and isinstance(value,str):
            value = value.strip()
        if key in FINANCE and value not in (None,''):
            value = format(amount(value,key).normalize(),'f')
        result[key] = value
    return canonical(result)

def lineage(con):
    parents = {r['record_id']:r['replaces_id'] for r in con.execute('select record_id,replaces_id from decision_entries') if r['replaces_id']}
    children = {v:k for k,v in parents.items()}
    def active(ident):
        seen = set()
        while ident in children and ident not in seen:
            seen.add(ident);ident = children[ident]
        return ident
    return active

def calculate(con, stage, meta, choices):
    existing = transaction_rows(con)
    by_id = {r['id']:r for r in existing}
    grouped = {}
    for r in existing:
        grouped.setdefault(r['statementId'],[]).append(r)
    follow = lineage(con)
    sheet = meta['sheets'][meta['settings']['sheet']]['name']
    physical = {(r['file_sha'],r['sheet'],r['source_row']):follow(r['id'])
                for r in con.execute('select id,file_sha,sheet,source_row from decision_records')}
    aliases = {};source_aliases = {}
    for value in con.execute('select raw_json from imports'):
        info = json.loads(value[0])
        for claim in info.get('statementClaims',[]):
            target=follow(claim['id'])
            aliases[(claim['file'],claim['sheet'],claim['row'])] = target
            if claim.get('sourceId') and target in by_id:
                source_aliases.setdefault((by_id[target]['statementId'],claim['sourceId']),set()).add(target)
    incoming = [(n,s,json.loads(encoded)) for n,s,encoded in stage.execute('select number,site_id,data from rows order by number')]
    repetitions = Counter((statement_key(s,r.get('date'),r.get('document')),core(r)) for _,s,r in incoming)
    from .statement_lifecycle import operations,tombstone_match
    deleted_operations=operations(con)
    used = set();plan = [];revisions = {}
    for number,site,row in incoming:
        key = statement_key(site,row.get('date'),row.get('document'))
        prior = grouped.get(key,[])
        revisions[key] = revision(prior) if prior else ''
        old = None;kind = 'added';action = 'add';message = ''
        claim = physical.get((meta['sha256'],sheet,number)) or aliases.get((meta['sha256'],sheet,number))
        choice = choices.get(str(number))
        if claim and claim in by_id:
            old = by_id[claim];kind = 'unchanged';action = 'keep'
            if old['statementId'] != key:
                raise HTTPException(409,'Физическая строка уже относится к другой ведомости')
        elif choice:
            action = choice.get('action')
            if action not in ('add','keep','replace'):
                raise HTTPException(422,'Выберите добавление, сохранение или замещение позиции')
            old_id = choice.get('oldId')
            if action != 'add':
                old = by_id.get(old_id)
                if old is None or old['statementId'] != key:
                    raise HTTPException(409,'Сопоставление относится к другой/устаревшей ведомости')
                kind = 'unchanged' if core(old) == core(row) else 'changed'
            else:
                if old_id:
                    raise HTTPException(422,'Новая строка не должна ссылаться на прежнюю позицию')
        else:
            candidates = [r for r in prior if row.get('sourceId') and (r.get('sourceId') == row['sourceId'] or r['id'] in source_aliases.get((key,row['sourceId']),set()))]
            if len(candidates) == 1:
                old = candidates[0]
                kind = 'unchanged' if core(old) == core(row) else 'changed'
                action = 'keep' if kind == 'unchanged' or old.get('_editedManually') else 'replace'
            elif len(candidates) > 1:
                kind = 'ambiguous';action = 'unresolved';message = 'Исходный ID неоднозначен'
            else:
                same = [r for r in prior if (r.get('_originKind') == 'manual' or not row.get('sourceId')) and core(r) == core(row)]
                possible = [r for r in prior if r.get('_originKind') == 'manual' and r.get('toolType') == row.get('toolType')]
                if len(same) == 1 and repetitions[(key,core(row))] == 1:
                    old = same[0];kind = 'unchanged';action = 'keep'
                elif same or possible or (not row.get('sourceId') and prior):
                    kind = 'ambiguous';action = 'unresolved';message = 'Укажите связь с прежней/ручной позицией или подтвердите самостоятельное добавление'
        if not old and tombstone_match(con,site,row,deleted_operations):
            kind='deleted';action='unresolved';message='Ранее удалено: только владелец может восстановить данные из истории'
        if old:
            if old['id'] in used:
                kind = 'ambiguous';action = 'unresolved';message = 'Одна прежняя позиция сопоставлена нескольким исходным строкам'
            else:
                used.add(old['id'])
        fields = [f for f in (*FIELDS,'reportPeriod') if old and f not in ('sourceId','site') and
                  (core({**old, f:row.get(f)}) != core(old))]
        plan.append({'row':number,'siteId':site,'statementId':key,'oldId':old['id'] if old else None,
                     'kind':kind,'action':action,'fields':fields,'message':message})
    unknown = set(choices)-{str(n) for n,_,_ in incoming}
    if unknown:
        raise HTTPException(422,'Сопоставление содержит строки вне выбранного диапазона')
    token = digest({'signature':meta['signature'],'revisions':revisions,'plan':plan})
    counts = dict(Counter(p['kind'] for p in plan))
    return {'token':token,'revisions':revisions,'rows':plan,'counts':counts,
            'ready':not any(p['action']=='unresolved' for p in plan),
            'confirmationRequired':any(p['kind'] in ('changed','ambiguous') or str(p['row']) in choices for p in plan),
            'statementCount':len(revisions)}

def prepare(folder,db):
    meta = read_meta(folder)
    if meta['status'] not in ('ready','checking') or meta.get('rejected'):
        return
    actor = actor_for(db,meta['actor'])
    from .statement_access import require_edit
    require_edit(db,actor)
    with closing(sqlite3.connect(Path(folder)/'rows.sqlite3')) as stage, db.connect(actor) as con:
        plan = calculate(con,stage,meta,meta.get('statementChoices',{}))
    meta['statementPlan'] = {k:v for k,v in plan.items() if k != 'rows'}
    meta['statementPlan']['sample'] = plan['rows'][:100]
    meta['summary']['statements'] = plan['statementCount']
    meta['statementConfirmedToken'] = None
    meta['status'] = 'ready'
    with closing(sqlite3.connect(Path(folder)/'rows.sqlite3')) as stage:
        stage.execute('create table if not exists statement_comparison(number integer primary key,data text not null)')
        stage.execute('delete from statement_comparison')
        stage.executemany('insert into statement_comparison values(?,?)',[(p['row'],canonical(p)) for p in plan['rows']])
        stage.commit()
    write_meta(folder,meta)

def commit(folder,db):
    meta = read_meta(folder);actor = actor_for(db,meta['actor'])
    if not meta.get('accepted') or meta.get('rejected'):
        raise HTTPException(422,'Нужен успешный предпросмотр без ошибок')
    if meta.get('versionPlan'):
        raise HTTPException(409,'Для исправления используйте сверку ведомостей по объекту, дате и акту')
    with closing(sqlite3.connect(Path(folder)/'rows.sqlite3')) as stage, db.connect(actor) as con:
        lock(db,con)
        for site, in stage.execute('select distinct site_id from rows'):
            authorized(db,con,actor,site)
        prior = con.execute('select raw_json from imports where hash=?',(meta['signature'],)).fetchone()
        if prior:
            meta.update(status='done',duplicate=True,committed=0)
        else:
            plan = calculate(con,stage,meta,meta.get('statementChoices',{}))
            saved = meta.get('statementPlan') or {}
            if saved.get('token') != plan['token']:
                raise HTTPException(409,'Данные ведомости изменились после предпросмотра; повторите сверку')
            if not plan['ready'] or plan['confirmationRequired'] and meta.get('statementConfirmedToken') != plan['token']:
                raise HTTPException(409,'Нужно явное подтверждение актуального сравнения')
            incoming = {n:(site,json.loads(encoded)) for n,site,encoded in stage.execute('select number,site_id,data from rows')}
            active = transaction_rows(con);by_id = {r['id']:r for r in active}
            by_statement = {}
            for r in active:
                by_statement.setdefault(r['statementId'],[]).append(r)
            changes = {};claims = [];stamp = now();sheet = meta['sheets'][meta['settings']['sheet']]['name']
            for p in plan['rows']:
                site,row = incoming[p['row']]
                old = by_id.get(p['oldId'])
                source_alias=row.get('sourceId')
                if p['action'] == 'keep':
                    ident = old['id']
                else:
                    ident = uuid4().hex
                    if old:
                        for field in ('sourceId','site','date','document'):row[field]=old.get(field)
                    row['_originKind'] = 'excel'
                    row['_lineage'] = old.get('_lineage',old['id']) if old else ident
                    document = old['documentId'] if old else (by_statement.get(p['statementId']) or [{}])[0].get('documentId')
                    document = document or 'statement-'+p['statementId']
                    change = {'id':ident,'oldId':old['id'] if old else None,'before':{f:old.get(f) for f in FIELDS} if old else None,
                              'data':row,'statementId':p['statementId'],'source':'Excel','fileSha':meta['sha256'],
                              'sheet':sheet,'sourceRow':p['row'],'siteId':site}
                    changes.setdefault(document,[]).append(change)
                claims.append({'file':meta['sha256'],'sheet':sheet,'row':p['row'],'id':ident,
                               'sourceId':source_alias})
            metadata = {k:meta[k] for k in ('sha256','name','signature','settings','mapping','processed','accepted','rejected','skipped','formulaCells','styles','date1904')}
            metadata.update(kind='statement-import',statementClaims=claims,comparisonCounts=plan['counts'])
            if db.backend == 'postgresql':
                db.check_capacity(con,meta['normalizedBytes']*4+len(changes)*4096+65536)
            con.execute('insert into imports values(?,?,?,?)',(meta['signature'],actor['id'],canonical(metadata),stamp))
            for document,items in changes.items():
                # Legacy physical documents may contain several acts. Each change
                # stays within its own statement, while sharing one atomic version.
                found = con.execute('select id from decision_documents where id=?',(document,)).fetchone()
                if found:
                    write_version(con,actor,document,meta['signature'],plan['token'],'Сверка отчёта Excel',items)
                else:
                    version = digest([plan['token'],document])
                    con.execute('insert into decision_documents values(?,?,?,?,?,?)',
                                (document,items[0]['siteId'],items[0]['data']['document'],actor['id'],stamp,meta['signature']))
                    con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                                (version,document,1,None,items[0]['siteId'],actor['id'],stamp,'initial','Импорт ведомости списаний',
                                 meta['signature'],canonical({'kind':'statement-import','statementId':items[0]['statementId']}),version))
                    for c in items:
                        con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                                    (c['id'],meta['signature'],c['fileSha'],c['sheet'],c['sourceRow'],c['siteId'],actor['id'],canonical(c['data'])))
                        con.execute('insert into decision_entries values(?,?,?,?,?)',(c['id'],document,version,c['siteId'],None))
            meta.update(status='done',duplicate=False,committed=sum(len(v) for v in changes.values()))
    write_meta(folder,meta)
    (Path(folder)/'source.xlsx').unlink(missing_ok=True)
    (Path(folder)/'rows.sqlite3').unlink(missing_ok=True)

class Reconcile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    choices: dict[str,dict] = Field(default_factory=dict, max_length=50000)

class Confirm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    token: str = Field(pattern=r'^[a-f0-9]{64}$')

def install(app,db,jobs,auth):
    def get(ident,request):
        actor = auth(request,True)
        from .writeoff_release import enabled
        if not enabled():raise HTTPException(403,'Раздел недоступен')
        from .statement_access import require_edit
        require_edit(db,actor)
        folder,meta = jobs.get(ident,actor)
        return actor,folder,meta

    @app.post('/api/decision-imports/{ident}/statement-compare')
    def compare(ident:str,body:Reconcile,request:Request):
        actor,folder,meta = get(ident,request)
        jobs.start(ident,actor,'statement-compare',body.choices)
        return {'id':ident,'status':'checking'}

    @app.post('/api/decision-imports/{ident}/statement-confirm')
    def confirm(ident:str,body:Confirm,request:Request):
        actor,folder,meta = get(ident,request)
        plan = meta.get('statementPlan') or {}
        if meta['status'] in ('done','committing') and meta.get('statementConfirmedToken')==body.token and plan.get('token')==body.token:
            return {'id':ident,'status':meta['status'],'duplicate':True}
        if meta['status'] != 'ready' or not plan.get('ready') or plan.get('token') != body.token:
            raise HTTPException(409,'Повторите сверку текущего набора')
        meta['statementConfirmedToken'] = body.token;write_meta(folder,meta)
        jobs.start(ident,actor,'commit')
        return {'id':ident,'status':'committing'}

    @app.get('/api/decision-imports/{ident}/statement-comparison')
    def comparison(ident:str,request:Request,page:int=1,limit:int=50):
        actor = auth(request)
        from .writeoff_release import enabled
        if not enabled() or actor['role'] not in ('manager','inspector') or page < 1 or not 1 <= limit <= 100:
            raise HTTPException(403,'Сверка доступна только руководителю')
        from .statement_access import require_edit
        require_edit(db,actor)
        folder,meta = jobs.get(ident,actor)
        with closing(sqlite3.connect(folder/'rows.sqlite3')) as con:
            items = []
            for encoded,after in con.execute('select c.data,r.data from statement_comparison c join rows r on r.number=c.number order by c.number limit ? offset ?',(limit,(page-1)*limit)):
                p = json.loads(encoded);p['after'] = json.loads(after);items.append(p)
            count = con.execute('select count(*) from statement_comparison').fetchone()[0]
        with db.connect(actor) as con:
            active = transaction_rows(con)
        by_id = {r['id']:r for r in active}
        for item in items:
            item['before'] = by_id.get(item['oldId'])
            item['candidates'] = [{'id':r['id'],'sourceId':r.get('sourceId'),'toolType':r.get('toolType')}
                                  for r in active if r['statementId'] == item['statementId']]
        return {'rows':items,'total':count,'page':page,'limit':limit,'plan':meta.get('statementPlan')}
