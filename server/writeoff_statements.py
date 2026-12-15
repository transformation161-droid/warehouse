"""One register from immutable active decision rows; existing v4 tables/RLS only."""
from contextlib import closing
from datetime import date
from decimal import Decimal
import csv
import io
import json
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from openpyxl import Workbook

from .database import now
from .decision_versions import ACTIVE, head, initial_document
from .decision_import import FIELDS, normalize
from .service import accessible
from .reports import safe_cell
from .writeoff_analytics import Query as LegacyQuery, iter_facts
from .statement_domain import FINANCE, LABELS, canonical, digest, statement_key, metrics, graphs, review_reasons

class Query(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    site: str = Field(default='', max_length=120)
    reportYear: int | None = Field(default=None, ge=1900, le=2200)
    reportPeriod: str = Field(default='', pattern=r'^$|^[0-9]{4}-Q[1-4]$')
    start: date | None = None
    end: date | None = None
    inventoryYear: int | None = Field(default=None, ge=1900, le=2200)
    act: str = Field(default='', max_length=500)
    q: str = Field(default='', max_length=200)
    toolType: str = Field(default='', max_length=500)
    reason: str = Field(default='', max_length=500)
    responsible: str = Field(default='', max_length=500)
    investigation: str = Field(default='', max_length=500)
    decisionType: str = Field(default='', max_length=500)
    caseCategory: str = Field(default='', max_length=500)
    metricField: str = Field(default='', pattern=r'^(|quantity|cost|residual|reimbursable|reimbursed)$')
    coverage: str = Field(default='', pattern=r'^(|complete|partial|empty)$')
    recovery: str = Field(default='', pattern=r'^(|review|paid|missing)$')
    graphYear: int | None = Field(default=None, ge=1900, le=2200)
    page: int = Field(default=1, ge=1, le=1000000)
    limit: int = Field(default=25, ge=1, le=100)
    matchesOnly: bool = False

    @model_validator(mode='after')
    def valid(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError('Интервал дат перевёрнут')
        if self.reportYear and self.reportPeriod and not self.reportPeriod.startswith(str(self.reportYear)+'-'):
            raise ValueError('Год и квартал не совпадают')
        return self

class Header(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    siteId: str = Field(min_length=1, max_length=80)
    date: date
    document: str = Field(min_length=1, max_length=500)
    reportPeriod: str = Field(pattern=r'^[0-9]{4}-Q[1-4]$')

class Write(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operationId: str = Field(pattern=r'^[a-f0-9]{32}$')
    expectedRevision: str = Field(default='', pattern=r'^$|^[a-f0-9]{64}$')
    header: Header
    rows: list[dict] = Field(min_length=1, max_length=2000)
    reason: str = Field(default='Изменение ведомости списаний', min_length=1, max_length=1200)

def parse(request):
    try:
        return Query.model_validate({k:v for k,v in request.query_params.items() if v != ''})
    except ValueError:
        raise HTTPException(422, 'Проверьте фильтры, даты и страницу')

def lock(db, con):
    con.execute('begin immediate')
    if db.backend == 'postgresql':
        con.execute('select pg_advisory_xact_lock(?)', (17005245,))

def authorized(db, con, actor, site):
    actual = con.execute('select role,active from users where id=?', (actor['id'],)).fetchone()
    if not actual or not actual['active'] or actual['role'] != 'manager':
        raise HTTPException(403, 'Финансовые изменения доступны только руководителю')
    row = con.execute("select data from records where collection='sites' and id=?", (site,)).fetchone()
    if not row or not accessible(con, actor, site):
        raise HTTPException(404, 'Объект не найден или недоступен')
    return json.loads(row['data'])['name']

def rows_for(db, actor, site=''):
    result = []
    for fact in iter_facts(db, actor, LegacyQuery(site=site), full=True):
        row = dict(fact['data'])
        row.update(id=fact['id'], siteId=fact['site_id'], siteName=fact['site_name'],
                   documentId=fact['document_id'], currentVersion=fact['current_version'],
                   sourceRow=fact['source_row'], sourceSheet=fact['sheet'],
                   origin='Вручную' if fact['data'].get('_originKind') == 'manual' else 'Excel',
                   legacyDate=fact.get('inventory_day').isoformat() if fact.get('inventory_day') else None,
                   legacyDateMethod=fact.get('inventoryDateMethod'),
                   authorId=fact.get('author_id'), recordedAt=fact.get('recorded_at'))
        row['statementId'] = statement_key(row['siteId'], row.get('date'), row.get('document'))
        row['review'] = review_reasons(row)
        if row.get('legacyDateMethod') != 'Дата акта':
            row['review'].append('Историческое уточнение/исключение даты: требуется сверка')
        result.append(row)
    return result

def header_matches(row, q):
    day = row.get('date') or ''
    if q.reportYear and not str(row.get('reportPeriod') or '').startswith(str(q.reportYear)+'-Q'):
        return False
    if q.reportPeriod and row.get('reportPeriod') != q.reportPeriod:
        return False
    if q.inventoryYear and not day.startswith(str(q.inventoryYear)+'-'):
        return False
    if q.start and day < q.start.isoformat() or q.end and day > q.end.isoformat():
        return False
    return not q.act or q.act.casefold() in str(row.get('document') or '').casefold()

def position_matches(row, q):
    for key in ('toolType', 'reason', 'responsible', 'investigation','decisionType','caseCategory'):
        if getattr(q, key) and str(row.get(key) or '').strip() != getattr(q, key):
            return False
    if q.metricField and q.coverage != 'all':
        from .statement_domain import amount
        v = amount(row.get(q.metricField),q.metricField)
        if q.coverage=='missing' and v is not None or q.coverage=='known' and v is None or q.coverage=='fractional' and (v is None or v==v.to_integral_value()):
            return False
    if q.q and q.q.casefold() not in ' '.join(str(row.get(f) or '') for f in FIELDS).casefold():
        return False
    if q.recovery == 'review' and not row['review']:
        return False
    if q.recovery == 'paid' and row.get('reimbursed') in (None, ''):
        return False
    if q.recovery == 'missing' and row.get('reimbursed') not in (None, ''):
        return False
    return True

def revision(rows):
    return digest(sorted([[r['id'], r['currentVersion']] for r in rows]))

def statement(rows, q=None):
    first = rows[0]
    periods = sorted({r.get('reportPeriod') or '' for r in rows})
    hits = [r for r in rows if q is None or position_matches(r, q)]
    return dict(id=first['statementId'], siteId=first['siteId'], siteName=first['siteName'],
                date=first.get('date'), document=first.get('document'), reportPeriods=periods,
                revision=revision(rows), rowCount=len(rows), matchingRows=len(hits),
                metrics=metrics(rows), reviewRows=sum(bool(r['review']) for r in rows),
                periodMismatch=any(r.get('date') and r.get('reportPeriod') and
                    f'{date.fromisoformat(r["date"]).year}-Q{(date.fromisoformat(r["date"]).month-1)//3+1}' != r['reportPeriod']
                    for r in rows))

def register(db, actor, q):
    rows = rows_for(db, actor, q.site)
    groups = {}
    for row in rows:
        groups.setdefault(row['statementId'], []).append(row)
    selected = []
    matched = []
    for items in groups.values():
        # A statement is a whole act. A quarter conflict never splits its totals.
        if not any(header_matches(r, q) for r in items):
            continue
        hits = [r for r in items if position_matches(r, q)]
        if not hits:
            continue
        selected.append(statement(items, q))
        matched.extend(r for r in hits if header_matches(r,q))
    selected.sort(key=lambda x: (x['date'] or '', x['document'] or '', x['id']), reverse=True)
    years = sorted({int(r['reportPeriod'][:4]) for r in rows if re.fullmatch(r'[0-9]{4}-Q[1-4]', str(r.get('reportPeriod') or ''))})
    graph_year = q.graphYear or q.reportYear or (years[-1] if years else date.today().year)
    position_filter = bool(q.q or q.toolType or q.reason or q.responsible or q.investigation or q.decisionType or q.caseCategory or q.recovery or q.coverage!='all')
    return dict(rows=selected[(q.page-1)*q.limit:q.page*q.limit], total=len(selected), page=q.page, limit=q.limit,
                statementCount=len(selected), reportYears=years,
                facets={f:sorted({str(r.get(f)) for r in rows if r.get(f) not in (None, '')})
                        for f in ('toolType', 'reason', 'responsible', 'investigation','decisionType','caseCategory')},
                graphs=graphs(matched, graph_year, bool(q.site)), graphYear=graph_year,
                graphScope='Только совпавшие позиции' if position_filter else 'Все позиции выбранных ведомостей',
                registerScope='Полные итоги подходящих ведомостей',
                graphMetrics=metrics(matched),
                reviewRows=sum(bool(r['review']) for r in matched))

def detail(db, actor, ident, q):
    rows = [r for r in rows_for(db, actor, q.site) if r['statementId'] == ident]
    if not rows:
        raise HTTPException(404, 'Ведомость не найдена или недоступна')
    result = statement(rows, q)
    visible = [r for r in rows if position_matches(r, q)] if q.matchesOnly else rows
    result.update(rows=visible[(q.page-1)*q.limit:q.page*q.limit], totalRows=len(visible),
                  page=q.page, limit=q.limit, fields=FIELDS,
                  exportScope='Совпавшие позиции' if q.matchesOnly else 'Полная ведомость')
    return result

def normalize_manual(values, header, site_name, old=None):
    editable = set(FIELDS)-{'sourceId', 'date', 'site', 'document'}
    if set(values)-editable-{'recordId'}:
        raise HTTPException(422, 'Объект, дата, акт и исходный ID позиции не переносятся в другую ведомость')
    source = {**{f:None for f in FIELDS}, **(old or {}), **values}
    source.update(site=site_name, siteId=header['siteId'], date=header['date'], document=header['document'],
                  sourceId=(old or {}).get('sourceId') or 'manual-'+uuid4().hex)
    mapping = {f:f for f in FIELDS}
    cells = {f:{'value':source.get(f), 'type':'s'} for f in FIELDS}
    row, errors = normalize(1, cells, mapping, {site_name.casefold():header['siteId']}, False)
    if errors or row is None:
        raise HTTPException(422, {'message':'Исправьте позицию', 'fields':errors})
    result = {**row, 'reportPeriod':header['reportPeriod'], '_originKind':(old or {}).get('_originKind', 'excel') if old else 'manual', '_editedManually':True}
    if old:
        # Keep raw source provenance; the immutable predecessor retains every old field.
        for f in ('sourceId', 'site', 'date', 'document', 'sourceCells', 'unmappedCells', '_originKind'):
            if f in old:
                result[f] = old[f]
    return result

def write_version(con, actor, document, signature, operation, reason, changes):
    """Append one version and only selected replacements; never retire neighbours."""
    stamp = now()
    old = head(con, document)
    ident = digest([operation, document])
    summary = {'kind':'statement-edit', 'statementId':changes[0]['statementId'], 'reason':reason,
               'statementIds':sorted({c['statementId'] for c in changes}),
               'changes':[{'statementId':c['statementId'],'before':c.get('before'), 'after':c['data'], 'source':c['source']} for c in changes]}
    con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident, document, old['number']+1, old['id'], old['site_id'], actor['id'], stamp,
                 'partial', reason, signature, canonical(summary), ident))
    for c in changes:
        if c.get('oldId'):
            con.execute('insert into decision_retirements values(?,?,?)', (c['oldId'], ident, old['site_id']))
        con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                    (c['id'], signature, c['fileSha'], c['sheet'], c['sourceRow'], old['site_id'], actor['id'], canonical(c['data'])))
        con.execute('insert into decision_entries values(?,?,?,?,?)',
                    (c['id'], document, ident, old['site_id'], c.get('oldId')))

def write(db, actor, body, ident=None):
    header = body.header.model_dump(mode='json')
    key = statement_key(header['siteId'], header['date'], header['document'])
    if ident and ident != key:
        raise HTTPException(409, 'Реквизиты ведомости не совпадают; ввод сохранён для сверки')
    payload_hash = digest(body.model_dump(mode='json'))
    operation = digest(['statement-manual', actor['id'], body.operationId])
    with db.connect(actor) as con:
        lock(db, con)
        name = authorized(db, con, actor, header['siteId'])
        duplicate = con.execute('select raw_json from imports where hash=?', (operation,)).fetchone()
        if duplicate:
            if json.loads(duplicate[0]).get('requestHash') != payload_hash:
                raise HTTPException(409, 'Идентификатор отправки уже использован для другого ввода')
            return {'id':key, 'duplicate':True}
        # Use the same transaction/snapshot after acquiring the application lock.
        existing = transaction_rows(con, header['siteId'])
        selected = [r for r in existing if r['statementId'] == key]
        if not ident and selected:
            raise HTTPException(409, {'message':'Такая ведомость уже существует', 'statementId':key})
        if ident and (not selected or body.expectedRevision != revision(selected)):
            raise HTTPException(409, 'Ведомость изменилась. Обновите её и сверьте сохранённый ввод')
        normalized = []
        seen = set()
        by_id = {r['id']:r for r in selected}
        for index, values in enumerate(body.rows, 1):
            old_id = values.get('recordId')
            if old_id and (old_id not in by_id or old_id in seen):
                raise HTTPException(409, 'Позиция устарела или относится к другой ведомости')
            if old_id:
                seen.add(old_id)
            before = by_id.get(old_id)
            data = normalize_manual(values, header, name, before)
            data['_lineage'] = (before or {}).get('_lineage') or old_id or uuid4().hex
            normalized.append({'id':uuid4().hex, 'oldId':old_id, 'before':source_fields(before) if before else None,
                               'data':data, 'statementId':key, 'source':'Вручную',
                               'fileSha':operation, 'sheet':'Вручную', 'sourceRow':index,
                               'documentId':before['documentId'] if before else None})
        if db.backend == 'postgresql':
            db.check_capacity(con, len(canonical(normalized).encode())*4+65536)
        con.execute('insert into imports values(?,?,?,?)',
                    (operation, actor['id'], canonical({'kind':'statement-manual','requestHash':payload_hash}), now()))
        grouped = {}
        for change in normalized:
            document = change['documentId'] or (selected[0]['documentId'] if selected else None)
            if document:
                grouped.setdefault(document, []).append(change)
        if not selected:
            document = 'statement-'+key
            stamp = now()
            con.execute('insert into decision_documents values(?,?,?,?,?,?)',
                        (document, header['siteId'], header['document'], actor['id'], stamp, operation))
            version = digest([operation, document])
            con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (version, document, 1, None, header['siteId'], actor['id'], stamp, 'initial',
                         'Создание ведомости списаний', operation,
                         canonical({'kind':'statement-create','statementId':key,'source':'Вручную'}), version))
            for c in normalized:
                con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                            (c['id'], operation, operation, c['sheet'], c['sourceRow'], header['siteId'], actor['id'], canonical(c['data'])))
                con.execute('insert into decision_entries values(?,?,?,?,?)',
                            (c['id'], document, version, header['siteId'], None))
        else:
            for document, changes in grouped.items():
                write_version(con, actor, document, operation, operation, body.reason, changes)
    return {'id':key, 'duplicate':False}

def source_fields(row):
    return {f:row.get(f) for f in FIELDS} if row else None

def transaction_rows(con, site=''):
    """Same active source inside the writer transaction; no independent connection."""
    result = []
    sql = '''select d.*,e.document_id,e.version_id,
       (select max(v.number) from decision_versions v where v.document_id=e.document_id) as current_version
       from decision_records d join decision_entries e on e.record_id=d.id
       where (?='' or d.site_id=?) and '''+ACTIVE
    for raw in con.execute(sql, (site, site)):
        raw = dict(raw)
        row = json.loads(raw['data'])
        row.update(id=raw['id'], siteId=raw['site_id'], documentId=raw['document_id'],
                   currentVersion=raw['current_version'])
        row['statementId'] = statement_key(row['siteId'], row.get('date'), row.get('document'))
        result.append(row)
    return result

def overview(db, actor, year):
    all_rows = rows_for(db, actor)
    rows = [r for r in all_rows if str(r.get('date') or '').startswith(str(year)+'-')]
    shortage = [r for r in rows if str(r.get('reason') or '').strip().casefold() == 'недостача']
    return {'year':year, 'years':sorted({int(r['date'][:4]) for r in all_rows if r.get('date')}), 'hasData':bool(rows), 'metrics':metrics(rows),
            'shortage':metrics(shortage), 'reviewRows':sum(bool(r['review']) for r in rows),
            'statementCount':len({r['statementId'] for r in rows}),
            'basis':'Год инвентаризации, включая позднее внесённые возвраты'}

def export(db, actor, q, ident, extension):
    rows = rows_for(db, actor, q.site)
    if ident:
        rows = [r for r in rows if r['statementId'] == ident]
        if not rows:
            raise HTTPException(404, 'Ведомость не найдена или недоступна')
        if q.matchesOnly:
            rows = [r for r in rows if position_matches(r, q)]
        title = 'Ведомость списаний'
        headers = list(FIELDS.values())+['Отчётный квартал','Источник','Автор','Время записи']
        table = [[r.get(f) for f in FIELDS]+[r.get('reportPeriod'),r['origin'],r.get('authorId'),r.get('recordedAt')] for r in rows]
    else:
        # Export all matching statements, not only the current page or 100 rows.
        groups = {}
        for r in rows:
            groups.setdefault(r['statementId'], []).append(r)
        items = [statement(rs, q) for rs in groups.values()
                 if any(header_matches(r,q) for r in rs) and any(position_matches(r,q) for r in rs)]
        items.sort(key=lambda r:r['date'] or '', reverse=True)
        headers = ['Дата инвентаризации','Объект','Акт','Отчётный квартал',*LABELS.values(),'Совпавших позиций']
        table = [[r['date'],r['siteName'],r['document'],', '.join(r['reportPeriods']),
                  *[r['metrics'][f]['value'] for f in FINANCE],r['matchingRows']] for r in items]
        title = 'Реестр списаний по инвентаризациям'
    if extension == 'csv':
        out = io.StringIO()
        writer = csv.writer(out, delimiter=';')
        writer.writerow(headers)
        writer.writerows([[safe_cell(v) for v in row] for row in table])
        content = ('\ufeff'+out.getvalue()).encode()
        mime = 'text/csv; charset=utf-8'
    else:
        book = Workbook()
        sheet = book.active
        sheet.title = 'Ведомость списаний' if ident else 'Реестр списаний'
        sheet.append([title]);sheet.append(headers)
        for row in table:
            sheet.append([safe_cell(v) for v in row])
        sheet.freeze_panes = 'F3' if ident else 'B3'
        sheet.auto_filter.ref = f'A2:{sheet.cell(2,len(headers)).column_letter}{sheet.max_row}'
        info = book.create_sheet('Область расчёта')
        info.append(['Отбор',canonical(q.model_dump(mode='json'))])
        info.append(['Область','Совпавшие позиции' if ident and q.matchesOnly else 'Полные ведомости'])
        info.append(['Правило','Суммы строки не умножаются на количество; дата акта и отчётный квартал независимы'])
        out = io.BytesIO();book.save(out);book.close();content = out.getvalue()
        mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return Response(content, media_type=mime, headers={'Content-Disposition':f'attachment; filename="instrakt-writeoff-statements.{extension}"'})

def install(app, db, auth):
    def actor(request, write=False):
        user = auth(request, write)
        from .writeoff_release import enabled
        if not enabled():
            raise HTTPException(404, 'Раздел аналитики списаний пока не включён')
        if user['role'] not in ('manager','inspector') or write and user['role'] != 'manager':
            raise HTTPException(403, 'Финансовые изменения доступны только руководителю')
        return user

    @app.get('/api/writeoff-statements')
    def list_statements(request:Request):
        return register(db, actor(request), parse(request))

    @app.get('/api/writeoff-statements-overview')
    def get_overview(request:Request, year:int=date.today().year):
        if not 1900 <= year <= 2200:
            raise HTTPException(422, 'Проверьте год')
        return overview(db, actor(request), year)

    @app.get('/api/writeoff-statements/export.{extension}')
    def export_register(extension:str, request:Request):
        if extension not in ('csv','xlsx'):
            raise HTTPException(404, 'Формат не найден')
        return export(db, actor(request), parse(request), None, extension)

    @app.get('/api/writeoff-statements/{ident}/export.{extension}')
    def export_statement(ident:str, extension:str, request:Request):
        if extension not in ('csv','xlsx'):
            raise HTTPException(404, 'Формат не найден')
        return export(db, actor(request), parse(request), ident, extension)

    @app.get('/api/writeoff-statements/{ident}/history')
    def history(ident:str, request:Request):
        user = actor(request);items = detail(db,user,ident,Query(limit=1))
        with db.connect(user) as con:
            documents = {r['documentId'] for r in rows_for(db,user,items['siteId']) if r['statementId'] == ident}
            versions = []
            for doc in sorted(documents):
                for v in con.execute('select * from decision_versions where document_id=? order by number desc',(doc,)):
                    data = dict(v);summary = json.loads(data.pop('summary_json'))
                    if ident in summary.get('statementIds',[]) or summary.get('statementId') in (None, ident):
                        data['summary'] = summary;versions.append(data)
        return {'rows':versions}

    @app.get('/api/writeoff-statements/{ident}')
    def get_statement(ident:str, request:Request):
        return detail(db, actor(request), ident, parse(request))

    @app.post('/api/writeoff-statements')
    def create_statement(body:Write, request:Request):
        return write(db, actor(request,True), body)

    @app.post('/api/writeoff-statements/{ident}')
    def edit_statement(ident:str, body:Write, request:Request):
        return write(db, actor(request,True), body, ident)
)
    coverage: str = Field(default='all', pattern=r'^(all|known|missing|fractional)
    recovery: str = Field(default='', pattern=r'^(|review|paid|missing)$')
    graphYear: int | None = Field(default=None, ge=1900, le=2200)
    page: int = Field(default=1, ge=1, le=1000000)
    limit: int = Field(default=25, ge=1, le=100)
    matchesOnly: bool = False

    @model_validator(mode='after')
    def valid(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError('Интервал дат перевёрнут')
        if self.reportYear and self.reportPeriod and not self.reportPeriod.startswith(str(self.reportYear)+'-'):
            raise ValueError('Год и квартал не совпадают')
        return self

class Header(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    siteId: str = Field(min_length=1, max_length=80)
    date: date
    document: str = Field(min_length=1, max_length=500)
    reportPeriod: str = Field(pattern=r'^[0-9]{4}-Q[1-4]$')

class Write(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operationId: str = Field(pattern=r'^[a-f0-9]{32}$')
    expectedRevision: str = Field(default='', pattern=r'^$|^[a-f0-9]{64}$')
    header: Header
    rows: list[dict] = Field(min_length=1, max_length=2000)
    reason: str = Field(default='Изменение ведомости списаний', min_length=1, max_length=1200)

def parse(request):
    try:
        return Query.model_validate({k:v for k,v in request.query_params.items() if v != ''})
    except ValueError:
        raise HTTPException(422, 'Проверьте фильтры, даты и страницу')

def lock(db, con):
    con.execute('begin immediate')
    if db.backend == 'postgresql':
        con.execute('select pg_advisory_xact_lock(?)', (17005245,))

def authorized(db, con, actor, site):
    actual = con.execute('select role,active from users where id=?', (actor['id'],)).fetchone()
    if not actual or not actual['active'] or actual['role'] != 'manager':
        raise HTTPException(403, 'Финансовые изменения доступны только руководителю')
    row = con.execute("select data from records where collection='sites' and id=?", (site,)).fetchone()
    if not row or not accessible(con, actor, site):
        raise HTTPException(404, 'Объект не найден или недоступен')
    return json.loads(row['data'])['name']

def rows_for(db, actor, site=''):
    result = []
    for fact in iter_facts(db, actor, LegacyQuery(site=site), full=True):
        row = dict(fact['data'])
        row.update(id=fact['id'], siteId=fact['site_id'], siteName=fact['site_name'],
                   documentId=fact['document_id'], currentVersion=fact['current_version'],
                   sourceRow=fact['source_row'], sourceSheet=fact['sheet'],
                   origin='Вручную' if fact['data'].get('_originKind') == 'manual' else 'Excel',
                   legacyDate=fact.get('inventory_day').isoformat() if fact.get('inventory_day') else None,
                   legacyDateMethod=fact.get('inventoryDateMethod'),
                   authorId=fact.get('author_id'), recordedAt=fact.get('recorded_at'))
        row['statementId'] = statement_key(row['siteId'], row.get('date'), row.get('document'))
        row['review'] = review_reasons(row)
        if row.get('legacyDateMethod') != 'Дата акта':
            row['review'].append('Историческое уточнение/исключение даты: требуется сверка')
        result.append(row)
    return result

def header_matches(row, q):
    day = row.get('date') or ''
    if q.reportYear and not str(row.get('reportPeriod') or '').startswith(str(q.reportYear)+'-Q'):
        return False
    if q.reportPeriod and row.get('reportPeriod') != q.reportPeriod:
        return False
    if q.inventoryYear and not day.startswith(str(q.inventoryYear)+'-'):
        return False
    if q.start and day < q.start.isoformat() or q.end and day > q.end.isoformat():
        return False
    return not q.act or q.act.casefold() in str(row.get('document') or '').casefold()

def position_matches(row, q):
    for key in ('toolType', 'reason', 'responsible', 'investigation'):
        if getattr(q, key) and str(row.get(key) or '').strip() != getattr(q, key):
            return False
    if q.q and q.q.casefold() not in ' '.join(str(row.get(f) or '') for f in FIELDS).casefold():
        return False
    if q.recovery == 'review' and not row['review']:
        return False
    if q.recovery == 'paid' and row.get('reimbursed') in (None, ''):
        return False
    if q.recovery == 'missing' and row.get('reimbursed') not in (None, ''):
        return False
    return True

def revision(rows):
    return digest(sorted([[r['id'], r['currentVersion']] for r in rows]))

def statement(rows, q=None):
    first = rows[0]
    periods = sorted({r.get('reportPeriod') or '' for r in rows})
    hits = [r for r in rows if q is None or position_matches(r, q)]
    return dict(id=first['statementId'], siteId=first['siteId'], siteName=first['siteName'],
                date=first.get('date'), document=first.get('document'), reportPeriods=periods,
                revision=revision(rows), rowCount=len(rows), matchingRows=len(hits),
                metrics=metrics(rows), reviewRows=sum(bool(r['review']) for r in rows),
                periodMismatch=any(r.get('date') and r.get('reportPeriod') and
                    f'{date.fromisoformat(r["date"]).year}-Q{(date.fromisoformat(r["date"]).month-1)//3+1}' != r['reportPeriod']
                    for r in rows))

def register(db, actor, q):
    rows = rows_for(db, actor, q.site)
    groups = {}
    for row in rows:
        groups.setdefault(row['statementId'], []).append(row)
    selected = []
    matched = []
    for items in groups.values():
        # A statement is a whole act. A quarter conflict never splits its totals.
        if not any(header_matches(r, q) for r in items):
            continue
        hits = [r for r in items if position_matches(r, q)]
        if not hits:
            continue
        selected.append(statement(items, q))
        matched.extend(hits)
    selected.sort(key=lambda x: (x['date'] or '', x['document'] or '', x['id']), reverse=True)
    years = sorted({int(r['reportPeriod'][:4]) for r in rows if re.fullmatch(r'[0-9]{4}-Q[1-4]', str(r.get('reportPeriod') or ''))})
    graph_year = q.graphYear or q.reportYear or (years[-1] if years else date.today().year)
    position_filter = bool(q.q or q.toolType or q.reason or q.responsible or q.investigation or q.recovery)
    return dict(rows=selected[(q.page-1)*q.limit:q.page*q.limit], total=len(selected), page=q.page, limit=q.limit,
                statementCount=len(selected), reportYears=years,
                facets={f:sorted({str(r.get(f)) for r in rows if r.get(f) not in (None, '')})
                        for f in ('toolType', 'reason', 'responsible', 'investigation')},
                graphs=graphs(matched, graph_year, bool(q.site)), graphYear=graph_year,
                graphScope='Только совпавшие позиции' if position_filter else 'Все позиции выбранных ведомостей',
                registerScope='Полные итоги подходящих ведомостей',
                graphMetrics=metrics(matched),
                reviewRows=sum(bool(r['review']) for r in matched))

def detail(db, actor, ident, q):
    rows = [r for r in rows_for(db, actor, q.site) if r['statementId'] == ident]
    if not rows:
        raise HTTPException(404, 'Ведомость не найдена или недоступна')
    result = statement(rows, q)
    visible = [r for r in rows if position_matches(r, q)] if q.matchesOnly else rows
    result.update(rows=visible[(q.page-1)*q.limit:q.page*q.limit], totalRows=len(visible),
                  page=q.page, limit=q.limit, fields=FIELDS,
                  exportScope='Совпавшие позиции' if q.matchesOnly else 'Полная ведомость')
    return result

def normalize_manual(values, header, site_name, old=None):
    editable = set(FIELDS)-{'sourceId', 'date', 'site', 'document'}
    if set(values)-editable-{'recordId'}:
        raise HTTPException(422, 'Объект, дата, акт и исходный ID позиции не переносятся в другую ведомость')
    source = {**{f:None for f in FIELDS}, **(old or {}), **values}
    source.update(site=site_name, siteId=header['siteId'], date=header['date'], document=header['document'],
                  sourceId=(old or {}).get('sourceId') or 'manual-'+uuid4().hex)
    mapping = {f:f for f in FIELDS}
    cells = {f:{'value':source.get(f), 'type':'s'} for f in FIELDS}
    row, errors = normalize(1, cells, mapping, {site_name.casefold():header['siteId']}, False)
    if errors or row is None:
        raise HTTPException(422, {'message':'Исправьте позицию', 'fields':errors})
    result = {**row, 'reportPeriod':header['reportPeriod'], '_originKind':(old or {}).get('_originKind', 'excel') if old else 'manual', '_editedManually':True}
    if old:
        # Keep raw source provenance; the immutable predecessor retains every old field.
        for f in ('sourceId', 'site', 'date', 'document', 'sourceCells', 'unmappedCells', '_originKind'):
            if f in old:
                result[f] = old[f]
    return result

def write_version(con, actor, document, signature, operation, reason, changes):
    """Append one version and only selected replacements; never retire neighbours."""
    stamp = now()
    old = head(con, document)
    ident = digest([operation, document])
    summary = {'kind':'statement-edit', 'statementId':changes[0]['statementId'], 'reason':reason,
               'statementIds':sorted({c['statementId'] for c in changes}),
               'changes':[{'statementId':c['statementId'],'before':c.get('before'), 'after':c['data'], 'source':c['source']} for c in changes]}
    con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident, document, old['number']+1, old['id'], old['site_id'], actor['id'], stamp,
                 'partial', reason, signature, canonical(summary), ident))
    for c in changes:
        if c.get('oldId'):
            con.execute('insert into decision_retirements values(?,?,?)', (c['oldId'], ident, old['site_id']))
        con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                    (c['id'], signature, c['fileSha'], c['sheet'], c['sourceRow'], old['site_id'], actor['id'], canonical(c['data'])))
        con.execute('insert into decision_entries values(?,?,?,?,?)',
                    (c['id'], document, ident, old['site_id'], c.get('oldId')))

def write(db, actor, body, ident=None):
    header = body.header.model_dump(mode='json')
    key = statement_key(header['siteId'], header['date'], header['document'])
    if ident and ident != key:
        raise HTTPException(409, 'Реквизиты ведомости не совпадают; ввод сохранён для сверки')
    payload_hash = digest(body.model_dump(mode='json'))
    operation = digest(['statement-manual', actor['id'], body.operationId])
    with db.connect(actor) as con:
        lock(db, con)
        name = authorized(db, con, actor, header['siteId'])
        duplicate = con.execute('select raw_json from imports where hash=?', (operation,)).fetchone()
        if duplicate:
            if json.loads(duplicate[0]).get('requestHash') != payload_hash:
                raise HTTPException(409, 'Идентификатор отправки уже использован для другого ввода')
            return {'id':key, 'duplicate':True}
        # Use the same transaction/snapshot after acquiring the application lock.
        existing = transaction_rows(con, header['siteId'])
        selected = [r for r in existing if r['statementId'] == key]
        if not ident and selected:
            raise HTTPException(409, {'message':'Такая ведомость уже существует', 'statementId':key})
        if ident and (not selected or body.expectedRevision != revision(selected)):
            raise HTTPException(409, 'Ведомость изменилась. Обновите её и сверьте сохранённый ввод')
        normalized = []
        seen = set()
        by_id = {r['id']:r for r in selected}
        for index, values in enumerate(body.rows, 1):
            old_id = values.get('recordId')
            if old_id and (old_id not in by_id or old_id in seen):
                raise HTTPException(409, 'Позиция устарела или относится к другой ведомости')
            if old_id:
                seen.add(old_id)
            before = by_id.get(old_id)
            data = normalize_manual(values, header, name, before)
            data['_lineage'] = (before or {}).get('_lineage') or old_id or uuid4().hex
            normalized.append({'id':uuid4().hex, 'oldId':old_id, 'before':source_fields(before) if before else None,
                               'data':data, 'statementId':key, 'source':'Вручную',
                               'fileSha':operation, 'sheet':'Вручную', 'sourceRow':index,
                               'documentId':before['documentId'] if before else None})
        if db.backend == 'postgresql':
            db.check_capacity(con, len(canonical(normalized).encode())*4+65536)
        con.execute('insert into imports values(?,?,?,?)',
                    (operation, actor['id'], canonical({'kind':'statement-manual','requestHash':payload_hash}), now()))
        grouped = {}
        for change in normalized:
            document = change['documentId'] or (selected[0]['documentId'] if selected else None)
            if document:
                grouped.setdefault(document, []).append(change)
        if not selected:
            document = 'statement-'+key
            stamp = now()
            con.execute('insert into decision_documents values(?,?,?,?,?,?)',
                        (document, header['siteId'], header['document'], actor['id'], stamp, operation))
            version = digest([operation, document])
            con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (version, document, 1, None, header['siteId'], actor['id'], stamp, 'initial',
                         'Создание ведомости списаний', operation,
                         canonical({'kind':'statement-create','statementId':key,'source':'Вручную'}), version))
            for c in normalized:
                con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                            (c['id'], operation, operation, c['sheet'], c['sourceRow'], header['siteId'], actor['id'], canonical(c['data'])))
                con.execute('insert into decision_entries values(?,?,?,?,?)',
                            (c['id'], document, version, header['siteId'], None))
        else:
            for document, changes in grouped.items():
                write_version(con, actor, document, operation, operation, body.reason, changes)
    return {'id':key, 'duplicate':False}

def source_fields(row):
    return {f:row.get(f) for f in FIELDS} if row else None

def transaction_rows(con, site=''):
    """Same active source inside the writer transaction; no independent connection."""
    result = []
    sql = '''select d.*,e.document_id,e.version_id,
       (select max(v.number) from decision_versions v where v.document_id=e.document_id) as current_version
       from decision_records d join decision_entries e on e.record_id=d.id
       where (?='' or d.site_id=?) and '''+ACTIVE
    for raw in con.execute(sql, (site, site)):
        raw = dict(raw)
        row = json.loads(raw['data'])
        row.update(id=raw['id'], siteId=raw['site_id'], documentId=raw['document_id'],
                   currentVersion=raw['current_version'])
        row['statementId'] = statement_key(row['siteId'], row.get('date'), row.get('document'))
        result.append(row)
    return result

def overview(db, actor, year):
    all_rows = rows_for(db, actor)
    rows = [r for r in all_rows if str(r.get('date') or '').startswith(str(year)+'-')]
    shortage = [r for r in rows if str(r.get('reason') or '').strip().casefold() == 'недостача']
    return {'year':year, 'years':sorted({int(r['date'][:4]) for r in all_rows if r.get('date')}), 'hasData':bool(rows), 'metrics':metrics(rows),
            'shortage':metrics(shortage), 'reviewRows':sum(bool(r['review']) for r in rows),
            'statementCount':len({r['statementId'] for r in rows}),
            'basis':'Год инвентаризации, включая позднее внесённые возвраты'}

def export(db, actor, q, ident, extension):
    rows = rows_for(db, actor, q.site)
    if ident:
        rows = [r for r in rows if r['statementId'] == ident]
        if not rows:
            raise HTTPException(404, 'Ведомость не найдена или недоступна')
        if q.matchesOnly:
            rows = [r for r in rows if position_matches(r, q)]
        title = 'Ведомость списаний'
        headers = list(FIELDS.values())+['Отчётный квартал','Источник','Автор','Время записи']
        table = [[r.get(f) for f in FIELDS]+[r.get('reportPeriod'),r['origin'],r.get('authorId'),r.get('recordedAt')] for r in rows]
    else:
        # Export all matching statements, not only the current page or 100 rows.
        groups = {}
        for r in rows:
            groups.setdefault(r['statementId'], []).append(r)
        items = [statement(rs, q) for rs in groups.values()
                 if any(header_matches(r,q) for r in rs) and any(position_matches(r,q) for r in rs)]
        items.sort(key=lambda r:r['date'] or '', reverse=True)
        headers = ['Дата инвентаризации','Объект','Акт','Отчётный квартал',*LABELS.values(),'Совпавших позиций']
        table = [[r['date'],r['siteName'],r['document'],', '.join(r['reportPeriods']),
                  *[r['metrics'][f]['value'] for f in FINANCE],r['matchingRows']] for r in items]
        title = 'Реестр списаний по инвентаризациям'
    if extension == 'csv':
        out = io.StringIO()
        writer = csv.writer(out, delimiter=';')
        writer.writerow(headers)
        writer.writerows([[safe_cell(v) for v in row] for row in table])
        content = ('\ufeff'+out.getvalue()).encode()
        mime = 'text/csv; charset=utf-8'
    else:
        book = Workbook()
        sheet = book.active
        sheet.title = 'Ведомость списаний' if ident else 'Реестр списаний'
        sheet.append([title]);sheet.append(headers)
        for row in table:
            sheet.append([safe_cell(v) for v in row])
        sheet.freeze_panes = 'F3' if ident else 'B3'
        sheet.auto_filter.ref = f'A2:{sheet.cell(2,len(headers)).column_letter}{sheet.max_row}'
        info = book.create_sheet('Область расчёта')
        info.append(['Отбор',canonical(q.model_dump(mode='json'))])
        info.append(['Область','Совпавшие позиции' if ident and q.matchesOnly else 'Полные ведомости'])
        info.append(['Правило','Суммы строки не умножаются на количество; дата акта и отчётный квартал независимы'])
        out = io.BytesIO();book.save(out);book.close();content = out.getvalue()
        mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return Response(content, media_type=mime, headers={'Content-Disposition':f'attachment; filename="instrakt-writeoff-statements.{extension}"'})

def install(app, db, auth):
    def actor(request, write=False):
        user = auth(request, write)
        from .writeoff_release import enabled
        if not enabled():
            raise HTTPException(404, 'Раздел аналитики списаний пока не включён')
        if user['role'] not in ('manager','inspector') or write and user['role'] != 'manager':
            raise HTTPException(403, 'Финансовые изменения доступны только руководителю')
        return user

    @app.get('/api/writeoff-statements')
    def list_statements(request:Request):
        return register(db, actor(request), parse(request))

    @app.get('/api/writeoff-statements-overview')
    def get_overview(request:Request, year:int=date.today().year):
        if not 1900 <= year <= 2200:
            raise HTTPException(422, 'Проверьте год')
        return overview(db, actor(request), year)

    @app.get('/api/writeoff-statements/export.{extension}')
    def export_register(extension:str, request:Request):
        if extension not in ('csv','xlsx'):
            raise HTTPException(404, 'Формат не найден')
        return export(db, actor(request), parse(request), None, extension)

    @app.get('/api/writeoff-statements/{ident}/export.{extension}')
    def export_statement(ident:str, extension:str, request:Request):
        if extension not in ('csv','xlsx'):
            raise HTTPException(404, 'Формат не найден')
        return export(db, actor(request), parse(request), ident, extension)

    @app.get('/api/writeoff-statements/{ident}/history')
    def history(ident:str, request:Request):
        user = actor(request);items = detail(db,user,ident,Query(limit=1))
        with db.connect(user) as con:
            documents = {r['documentId'] for r in rows_for(db,user,items['siteId']) if r['statementId'] == ident}
            versions = []
            for doc in sorted(documents):
                for v in con.execute('select * from decision_versions where document_id=? order by number desc',(doc,)):
                    data = dict(v);summary = json.loads(data.pop('summary_json'))
                    if ident in summary.get('statementIds',[]) or summary.get('statementId') in (None, ident):
                        data['summary'] = summary;versions.append(data)
        return {'rows':versions}

    @app.get('/api/writeoff-statements/{ident}')
    def get_statement(ident:str, request:Request):
        return detail(db, actor(request), ident, parse(request))

    @app.post('/api/writeoff-statements')
    def create_statement(body:Write, request:Request):
        return write(db, actor(request,True), body)

    @app.post('/api/writeoff-statements/{ident}')
    def edit_statement(ident:str, body:Write, request:Request):
        return write(db, actor(request,True), body, ident)
)
    recovery: str = Field(default='', pattern=r'^(|review|paid|missing)$')
    graphYear: int | None = Field(default=None, ge=1900, le=2200)
    page: int = Field(default=1, ge=1, le=1000000)
    limit: int = Field(default=25, ge=1, le=100)
    matchesOnly: bool = False

    @model_validator(mode='after')
    def valid(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError('Интервал дат перевёрнут')
        if self.reportYear and self.reportPeriod and not self.reportPeriod.startswith(str(self.reportYear)+'-'):
            raise ValueError('Год и квартал не совпадают')
        return self

class Header(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    siteId: str = Field(min_length=1, max_length=80)
    date: date
    document: str = Field(min_length=1, max_length=500)
    reportPeriod: str = Field(pattern=r'^[0-9]{4}-Q[1-4]$')

class Write(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operationId: str = Field(pattern=r'^[a-f0-9]{32}$')
    expectedRevision: str = Field(default='', pattern=r'^$|^[a-f0-9]{64}$')
    header: Header
    rows: list[dict] = Field(min_length=1, max_length=2000)
    reason: str = Field(default='Изменение ведомости списаний', min_length=1, max_length=1200)

def parse(request):
    try:
        return Query.model_validate({k:v for k,v in request.query_params.items() if v != ''})
    except ValueError:
        raise HTTPException(422, 'Проверьте фильтры, даты и страницу')

def lock(db, con):
    con.execute('begin immediate')
    if db.backend == 'postgresql':
        con.execute('select pg_advisory_xact_lock(?)', (17005245,))

def authorized(db, con, actor, site):
    actual = con.execute('select role,active from users where id=?', (actor['id'],)).fetchone()
    if not actual or not actual['active'] or actual['role'] != 'manager':
        raise HTTPException(403, 'Финансовые изменения доступны только руководителю')
    row = con.execute("select data from records where collection='sites' and id=?", (site,)).fetchone()
    if not row or not accessible(con, actor, site):
        raise HTTPException(404, 'Объект не найден или недоступен')
    return json.loads(row['data'])['name']

def rows_for(db, actor, site=''):
    result = []
    for fact in iter_facts(db, actor, LegacyQuery(site=site), full=True):
        row = dict(fact['data'])
        row.update(id=fact['id'], siteId=fact['site_id'], siteName=fact['site_name'],
                   documentId=fact['document_id'], currentVersion=fact['current_version'],
                   sourceRow=fact['source_row'], sourceSheet=fact['sheet'],
                   origin='Вручную' if fact['data'].get('_originKind') == 'manual' else 'Excel',
                   legacyDate=fact.get('inventory_day').isoformat() if fact.get('inventory_day') else None,
                   legacyDateMethod=fact.get('inventoryDateMethod'),
                   authorId=fact.get('author_id'), recordedAt=fact.get('recorded_at'))
        row['statementId'] = statement_key(row['siteId'], row.get('date'), row.get('document'))
        row['review'] = review_reasons(row)
        if row.get('legacyDateMethod') != 'Дата акта':
            row['review'].append('Историческое уточнение/исключение даты: требуется сверка')
        result.append(row)
    return result

def header_matches(row, q):
    day = row.get('date') or ''
    if q.reportYear and not str(row.get('reportPeriod') or '').startswith(str(q.reportYear)+'-Q'):
        return False
    if q.reportPeriod and row.get('reportPeriod') != q.reportPeriod:
        return False
    if q.inventoryYear and not day.startswith(str(q.inventoryYear)+'-'):
        return False
    if q.start and day < q.start.isoformat() or q.end and day > q.end.isoformat():
        return False
    return not q.act or q.act.casefold() in str(row.get('document') or '').casefold()

def position_matches(row, q):
    for key in ('toolType', 'reason', 'responsible', 'investigation'):
        if getattr(q, key) and str(row.get(key) or '').strip() != getattr(q, key):
            return False
    if q.q and q.q.casefold() not in ' '.join(str(row.get(f) or '') for f in FIELDS).casefold():
        return False
    if q.recovery == 'review' and not row['review']:
        return False
    if q.recovery == 'paid' and row.get('reimbursed') in (None, ''):
        return False
    if q.recovery == 'missing' and row.get('reimbursed') not in (None, ''):
        return False
    return True

def revision(rows):
    return digest(sorted([[r['id'], r['currentVersion']] for r in rows]))

def statement(rows, q=None):
    first = rows[0]
    periods = sorted({r.get('reportPeriod') or '' for r in rows})
    hits = [r for r in rows if q is None or position_matches(r, q)]
    return dict(id=first['statementId'], siteId=first['siteId'], siteName=first['siteName'],
                date=first.get('date'), document=first.get('document'), reportPeriods=periods,
                revision=revision(rows), rowCount=len(rows), matchingRows=len(hits),
                metrics=metrics(rows), reviewRows=sum(bool(r['review']) for r in rows),
                periodMismatch=any(r.get('date') and r.get('reportPeriod') and
                    f'{date.fromisoformat(r["date"]).year}-Q{(date.fromisoformat(r["date"]).month-1)//3+1}' != r['reportPeriod']
                    for r in rows))

def register(db, actor, q):
    rows = rows_for(db, actor, q.site)
    groups = {}
    for row in rows:
        groups.setdefault(row['statementId'], []).append(row)
    selected = []
    matched = []
    for items in groups.values():
        # A statement is a whole act. A quarter conflict never splits its totals.
        if not any(header_matches(r, q) for r in items):
            continue
        hits = [r for r in items if position_matches(r, q)]
        if not hits:
            continue
        selected.append(statement(items, q))
        matched.extend(hits)
    selected.sort(key=lambda x: (x['date'] or '', x['document'] or '', x['id']), reverse=True)
    years = sorted({int(r['reportPeriod'][:4]) for r in rows if re.fullmatch(r'[0-9]{4}-Q[1-4]', str(r.get('reportPeriod') or ''))})
    graph_year = q.graphYear or q.reportYear or (years[-1] if years else date.today().year)
    position_filter = bool(q.q or q.toolType or q.reason or q.responsible or q.investigation or q.recovery)
    return dict(rows=selected[(q.page-1)*q.limit:q.page*q.limit], total=len(selected), page=q.page, limit=q.limit,
                statementCount=len(selected), reportYears=years,
                facets={f:sorted({str(r.get(f)) for r in rows if r.get(f) not in (None, '')})
                        for f in ('toolType', 'reason', 'responsible', 'investigation')},
                graphs=graphs(matched, graph_year, bool(q.site)), graphYear=graph_year,
                graphScope='Только совпавшие позиции' if position_filter else 'Все позиции выбранных ведомостей',
                registerScope='Полные итоги подходящих ведомостей',
                graphMetrics=metrics(matched),
                reviewRows=sum(bool(r['review']) for r in matched))

def detail(db, actor, ident, q):
    rows = [r for r in rows_for(db, actor, q.site) if r['statementId'] == ident]
    if not rows:
        raise HTTPException(404, 'Ведомость не найдена или недоступна')
    result = statement(rows, q)
    visible = [r for r in rows if position_matches(r, q)] if q.matchesOnly else rows
    result.update(rows=visible[(q.page-1)*q.limit:q.page*q.limit], totalRows=len(visible),
                  page=q.page, limit=q.limit, fields=FIELDS,
                  exportScope='Совпавшие позиции' if q.matchesOnly else 'Полная ведомость')
    return result

def normalize_manual(values, header, site_name, old=None):
    editable = set(FIELDS)-{'sourceId', 'date', 'site', 'document'}
    if set(values)-editable-{'recordId'}:
        raise HTTPException(422, 'Объект, дата, акт и исходный ID позиции не переносятся в другую ведомость')
    source = {**{f:None for f in FIELDS}, **(old or {}), **values}
    source.update(site=site_name, siteId=header['siteId'], date=header['date'], document=header['document'],
                  sourceId=(old or {}).get('sourceId') or 'manual-'+uuid4().hex)
    mapping = {f:f for f in FIELDS}
    cells = {f:{'value':source.get(f), 'type':'s'} for f in FIELDS}
    row, errors = normalize(1, cells, mapping, {site_name.casefold():header['siteId']}, False)
    if errors or row is None:
        raise HTTPException(422, {'message':'Исправьте позицию', 'fields':errors})
    result = {**row, 'reportPeriod':header['reportPeriod'], '_originKind':(old or {}).get('_originKind', 'excel') if old else 'manual', '_editedManually':True}
    if old:
        # Keep raw source provenance; the immutable predecessor retains every old field.
        for f in ('sourceId', 'site', 'date', 'document', 'sourceCells', 'unmappedCells', '_originKind'):
            if f in old:
                result[f] = old[f]
    return result

def write_version(con, actor, document, signature, operation, reason, changes):
    """Append one version and only selected replacements; never retire neighbours."""
    stamp = now()
    old = head(con, document)
    ident = digest([operation, document])
    summary = {'kind':'statement-edit', 'statementId':changes[0]['statementId'], 'reason':reason,
               'statementIds':sorted({c['statementId'] for c in changes}),
               'changes':[{'statementId':c['statementId'],'before':c.get('before'), 'after':c['data'], 'source':c['source']} for c in changes]}
    con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                (ident, document, old['number']+1, old['id'], old['site_id'], actor['id'], stamp,
                 'partial', reason, signature, canonical(summary), ident))
    for c in changes:
        if c.get('oldId'):
            con.execute('insert into decision_retirements values(?,?,?)', (c['oldId'], ident, old['site_id']))
        con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                    (c['id'], signature, c['fileSha'], c['sheet'], c['sourceRow'], old['site_id'], actor['id'], canonical(c['data'])))
        con.execute('insert into decision_entries values(?,?,?,?,?)',
                    (c['id'], document, ident, old['site_id'], c.get('oldId')))

def write(db, actor, body, ident=None):
    header = body.header.model_dump(mode='json')
    key = statement_key(header['siteId'], header['date'], header['document'])
    if ident and ident != key:
        raise HTTPException(409, 'Реквизиты ведомости не совпадают; ввод сохранён для сверки')
    payload_hash = digest(body.model_dump(mode='json'))
    operation = digest(['statement-manual', actor['id'], body.operationId])
    with db.connect(actor) as con:
        lock(db, con)
        name = authorized(db, con, actor, header['siteId'])
        duplicate = con.execute('select raw_json from imports where hash=?', (operation,)).fetchone()
        if duplicate:
            if json.loads(duplicate[0]).get('requestHash') != payload_hash:
                raise HTTPException(409, 'Идентификатор отправки уже использован для другого ввода')
            return {'id':key, 'duplicate':True}
        # Use the same transaction/snapshot after acquiring the application lock.
        existing = transaction_rows(con, header['siteId'])
        selected = [r for r in existing if r['statementId'] == key]
        if not ident and selected:
            raise HTTPException(409, {'message':'Такая ведомость уже существует', 'statementId':key})
        if ident and (not selected or body.expectedRevision != revision(selected)):
            raise HTTPException(409, 'Ведомость изменилась. Обновите её и сверьте сохранённый ввод')
        normalized = []
        seen = set()
        by_id = {r['id']:r for r in selected}
        for index, values in enumerate(body.rows, 1):
            old_id = values.get('recordId')
            if old_id and (old_id not in by_id or old_id in seen):
                raise HTTPException(409, 'Позиция устарела или относится к другой ведомости')
            if old_id:
                seen.add(old_id)
            before = by_id.get(old_id)
            data = normalize_manual(values, header, name, before)
            data['_lineage'] = (before or {}).get('_lineage') or old_id or uuid4().hex
            normalized.append({'id':uuid4().hex, 'oldId':old_id, 'before':source_fields(before) if before else None,
                               'data':data, 'statementId':key, 'source':'Вручную',
                               'fileSha':operation, 'sheet':'Вручную', 'sourceRow':index,
                               'documentId':before['documentId'] if before else None})
        if db.backend == 'postgresql':
            db.check_capacity(con, len(canonical(normalized).encode())*4+65536)
        con.execute('insert into imports values(?,?,?,?)',
                    (operation, actor['id'], canonical({'kind':'statement-manual','requestHash':payload_hash}), now()))
        grouped = {}
        for change in normalized:
            document = change['documentId'] or (selected[0]['documentId'] if selected else None)
            if document:
                grouped.setdefault(document, []).append(change)
        if not selected:
            document = 'statement-'+key
            stamp = now()
            con.execute('insert into decision_documents values(?,?,?,?,?,?)',
                        (document, header['siteId'], header['document'], actor['id'], stamp, operation))
            version = digest([operation, document])
            con.execute('insert into decision_versions values(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (version, document, 1, None, header['siteId'], actor['id'], stamp, 'initial',
                         'Создание ведомости списаний', operation,
                         canonical({'kind':'statement-create','statementId':key,'source':'Вручную'}), version))
            for c in normalized:
                con.execute('insert into decision_records values(?,?,?,?,?,?,?,?)',
                            (c['id'], operation, operation, c['sheet'], c['sourceRow'], header['siteId'], actor['id'], canonical(c['data'])))
                con.execute('insert into decision_entries values(?,?,?,?,?)',
                            (c['id'], document, version, header['siteId'], None))
        else:
            for document, changes in grouped.items():
                write_version(con, actor, document, operation, operation, body.reason, changes)
    return {'id':key, 'duplicate':False}

def source_fields(row):
    return {f:row.get(f) for f in FIELDS} if row else None

def transaction_rows(con, site=''):
    """Same active source inside the writer transaction; no independent connection."""
    result = []
    sql = '''select d.*,e.document_id,e.version_id,
       (select max(v.number) from decision_versions v where v.document_id=e.document_id) as current_version
       from decision_records d join decision_entries e on e.record_id=d.id
       where (?='' or d.site_id=?) and '''+ACTIVE
    for raw in con.execute(sql, (site, site)):
        raw = dict(raw)
        row = json.loads(raw['data'])
        row.update(id=raw['id'], siteId=raw['site_id'], documentId=raw['document_id'],
                   currentVersion=raw['current_version'])
        row['statementId'] = statement_key(row['siteId'], row.get('date'), row.get('document'))
        result.append(row)
    return result

def overview(db, actor, year):
    all_rows = rows_for(db, actor)
    rows = [r for r in all_rows if str(r.get('date') or '').startswith(str(year)+'-')]
    shortage = [r for r in rows if str(r.get('reason') or '').strip().casefold() == 'недостача']
    return {'year':year, 'years':sorted({int(r['date'][:4]) for r in all_rows if r.get('date')}), 'hasData':bool(rows), 'metrics':metrics(rows),
            'shortage':metrics(shortage), 'reviewRows':sum(bool(r['review']) for r in rows),
            'statementCount':len({r['statementId'] for r in rows}),
            'basis':'Год инвентаризации, включая позднее внесённые возвраты'}

def export(db, actor, q, ident, extension):
    rows = rows_for(db, actor, q.site)
    if ident:
        rows = [r for r in rows if r['statementId'] == ident]
        if not rows:
            raise HTTPException(404, 'Ведомость не найдена или недоступна')
        if q.matchesOnly:
            rows = [r for r in rows if position_matches(r, q)]
        title = 'Ведомость списаний'
        headers = list(FIELDS.values())+['Отчётный квартал','Источник','Автор','Время записи']
        table = [[r.get(f) for f in FIELDS]+[r.get('reportPeriod'),r['origin'],r.get('authorId'),r.get('recordedAt')] for r in rows]
    else:
        # Export all matching statements, not only the current page or 100 rows.
        groups = {}
        for r in rows:
            groups.setdefault(r['statementId'], []).append(r)
        items = [statement(rs, q) for rs in groups.values()
                 if any(header_matches(r,q) for r in rs) and any(position_matches(r,q) for r in rs)]
        items.sort(key=lambda r:r['date'] or '', reverse=True)
        headers = ['Дата инвентаризации','Объект','Акт','Отчётный квартал',*LABELS.values(),'Совпавших позиций']
        table = [[r['date'],r['siteName'],r['document'],', '.join(r['reportPeriods']),
                  *[r['metrics'][f]['value'] for f in FINANCE],r['matchingRows']] for r in items]
        title = 'Реестр списаний по инвентаризациям'
    if extension == 'csv':
        out = io.StringIO()
        writer = csv.writer(out, delimiter=';')
        writer.writerow(headers)
        writer.writerows([[safe_cell(v) for v in row] for row in table])
        content = ('\ufeff'+out.getvalue()).encode()
        mime = 'text/csv; charset=utf-8'
    else:
        book = Workbook()
        sheet = book.active
        sheet.title = 'Ведомость списаний' if ident else 'Реестр списаний'
        sheet.append([title]);sheet.append(headers)
        for row in table:
            sheet.append([safe_cell(v) for v in row])
        sheet.freeze_panes = 'F3' if ident else 'B3'
        sheet.auto_filter.ref = f'A2:{sheet.cell(2,len(headers)).column_letter}{sheet.max_row}'
        info = book.create_sheet('Область расчёта')
        info.append(['Отбор',canonical(q.model_dump(mode='json'))])
        info.append(['Область','Совпавшие позиции' if ident and q.matchesOnly else 'Полные ведомости'])
        info.append(['Правило','Суммы строки не умножаются на количество; дата акта и отчётный квартал независимы'])
        out = io.BytesIO();book.save(out);book.close();content = out.getvalue()
        mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return Response(content, media_type=mime, headers={'Content-Disposition':f'attachment; filename="instrakt-writeoff-statements.{extension}"'})

def install(app, db, auth):
    def actor(request, write=False):
        user = auth(request, write)
        from .writeoff_release import enabled
        if not enabled():
            raise HTTPException(404, 'Раздел аналитики списаний пока не включён')
        if user['role'] not in ('manager','inspector') or write and user['role'] != 'manager':
            raise HTTPException(403, 'Финансовые изменения доступны только руководителю')
        return user

    @app.get('/api/writeoff-statements')
    def list_statements(request:Request):
        return register(db, actor(request), parse(request))

    @app.get('/api/writeoff-statements-overview')
    def get_overview(request:Request, year:int=date.today().year):
        if not 1900 <= year <= 2200:
            raise HTTPException(422, 'Проверьте год')
        return overview(db, actor(request), year)

    @app.get('/api/writeoff-statements/export.{extension}')
    def export_register(extension:str, request:Request):
        if extension not in ('csv','xlsx'):
            raise HTTPException(404, 'Формат не найден')
        return export(db, actor(request), parse(request), None, extension)

    @app.get('/api/writeoff-statements/{ident}/export.{extension}')
    def export_statement(ident:str, extension:str, request:Request):
        if extension not in ('csv','xlsx'):
            raise HTTPException(404, 'Формат не найден')
        return export(db, actor(request), parse(request), ident, extension)

    @app.get('/api/writeoff-statements/{ident}/history')
    def history(ident:str, request:Request):
        user = actor(request);items = detail(db,user,ident,Query(limit=1))
        with db.connect(user) as con:
            documents = {r['documentId'] for r in rows_for(db,user,items['siteId']) if r['statementId'] == ident}
            versions = []
            for doc in sorted(documents):
                for v in con.execute('select * from decision_versions where document_id=? order by number desc',(doc,)):
                    data = dict(v);summary = json.loads(data.pop('summary_json'))
                    if ident in summary.get('statementIds',[]) or summary.get('statementId') in (None, ident):
                        data['summary'] = summary;versions.append(data)
        return {'rows':versions}

    @app.get('/api/writeoff-statements/{ident}')
    def get_statement(ident:str, request:Request):
        return detail(db, actor(request), ident, parse(request))

    @app.post('/api/writeoff-statements')
    def create_statement(body:Write, request:Request):
        return write(db, actor(request,True), body)

    @app.post('/api/writeoff-statements/{ident}')
    def edit_statement(ident:str, body:Write, request:Request):
        return write(db, actor(request,True), body, ident)
