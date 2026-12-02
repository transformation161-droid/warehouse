"""Manager-only plan correction. Reuses existing guards, audit and durable receipts."""
import json
import sqlite3

import psycopg
from fastapi import Request
from pydantic import Field

from .database import digest, now
from .models import Model
from .offline import canonical, receipt, store_receipt
from .service import accessible, fail, get_record


class LinkInspection(Model):
    mutationId: str = Field(min_length=12, max_length=100)
    expectedVersion: int = Field(ge=1)
    inspectionId: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,80}$')
    expectedInspectionVersion: int = Field(ge=1)


def manager(actor):
    if actor['role'] != 'manager':
        fail('Связать проведённую проверку может только руководитель', 403)


def visit_record(con, actor, ident):
    row = get_record(con, 'visits', ident)
    if not row or not accessible(con, actor, row['site_id']):
        fail('Выезд недоступен', 404)
    return row, json.loads(row['data'])


def candidates(db, actor, ident):
    manager(actor)
    with db.connect(actor) as con:
        row, visit = visit_record(con, actor, ident)
        if visit['status'] != 'planned':
            fail('Связать акт можно только с запланированным выездом', 409)
        used = {json.loads(r['data']).get('inspectionId') for r in con.execute(
            "select data from records where collection='visits'")}
        eligible, other_dates = [], []
        authored = linked = 0
        for ins in con.execute("select * from records where collection='inspections' and site_id=?", (row['site_id'],)):
            if ins['author_id'] != visit['assignedTo']:
                continue
            authored += 1
            if ins['id'] in used:
                linked += 1
                continue
            data = json.loads(ins['data'])
            item = {'id':ins['id'], 'version':ins['version'], 'date':data['date'], 'inspector':data['inspector']}
            (eligible if data['date'] == visit['date'] else other_dates).append(item)
        eligible.sort(key=lambda i:(i['date'], i['id']))
        other_dates.sort(key=lambda i:(i['date'], i['id']))
        reasons = []
        if not eligible:
            if not authored:
                reasons.append('Нет проведённого акта назначенного исполнителя на этом объекте.')
            if linked:
                reasons.append('Акты, уже связанные с другим выездом, недоступны для повторной привязки.')
            if other_dates:
                reasons.append('Есть акты с другой датой. При необходимости отдельно измените дату плана, затем откройте привязку снова. Дата акта не меняется.')
        return {'visit':{'id':ident, 'version':row['version'], **visit},
                'candidates':eligible, 'otherDates':other_dates, 'reasons':reasons}


def link(db, actor, ident, body):
    manager(actor)
    # Namespace in the hash prevents reusing an existing /changes mutation ID.
    body_hash = digest(canonical({'operation':'link-existing-inspection', 'visitId':ident,
                                  **body.model_dump(mode='json')}))
    try:
        with db.connect(actor) as con:
            con.execute('begin immediate')  # PG adapter serializes across processes/workers.
            saved = receipt(con, actor, body.mutationId, 'changes', body_hash)
            if saved:
                return saved
            if con.execute('select 1 from mutations where user_id=? and id=?',
                           (actor['id'], body.mutationId)).fetchone():
                fail('Идентификатор операции уже использован', 409)
            row, visit = visit_record(con, actor, ident)
            if row['version'] != body.expectedVersion:
                fail('Выезд изменён другим пользователем. Обновите план и выберите акт заново.', 409)
            if visit['status'] != 'planned':
                fail('Связать акт можно только с запланированным выездом', 409)
            ins = get_record(con, 'inspections', body.inspectionId)
            if not ins or not accessible(con, actor, ins['site_id']):
                fail('Акт недоступен', 404)
            if ins['version'] != body.expectedInspectionVersion:
                fail('Версия акта изменилась. Обновите данные.', 409)
            data = json.loads(ins['data'])
            if ins['site_id'] != row['site_id']:
                fail('Акт относится к другому объекту', 422)
            if ins['author_id'] != visit['assignedTo']:
                fail('Автор акта не совпадает с назначенным исполнителем', 422)
            if data['date'] != visit['date']:
                fail('Дата акта отличается от плана. Сначала отдельно и явно измените дату выезда.', 422)
            if con.execute("select 1 from records where collection='visits' and json_extract(data,'$.inspectionId')=?",
                           (body.inspectionId,)).fetchone():
                fail('Этот акт уже связан с другим выездом', 409)
            if db.backend == 'postgresql':
                db.check_capacity(con, 65536)
            assignee = con.execute('select * from users where id=? and active=1', (visit['assignedTo'],)).fetchone()
            if not assignee or assignee['role'] == 'viewer' or not accessible(con, dict(assignee), row['site_id']):
                fail('Назначенному исполнителю больше недоступен объект', 422)
            # Preserve even historical display names/legacy fields byte-for-value.
            # Existing database RLS, version/terminal guards and audit triggers remain in force.
            data = {**visit, 'status':'completed', 'inspectionId':body.inspectionId}
            con.execute("update records set data=?,version=version+1,updated_at=? where collection='visits' and id=?",
                        (json.dumps(data, ensure_ascii=False, sort_keys=True), now(), ident))
            updated = get_record(con, 'visits', ident)
            return store_receipt(con, actor, body.mutationId, 'changes', body_hash, 200,
                {'visitId':ident, 'inspectionId':body.inspectionId, 'version':updated['version'],
                 'linkedAt':updated['updated_at']},
                [{'collection':'visits','id':ident,'siteId':row['site_id'],'version':updated['version']},
                 {'collection':'inspections','id':body.inspectionId,'siteId':ins['site_id'],'version':ins['version']}])
    except (sqlite3.IntegrityError, psycopg.IntegrityError):
        fail('Операция запрещена правилами базы данных', 403)


def install(app, db, auth):
    @app.get('/api/visits/{ident}/inspection-candidates')
    def get_candidates(ident: str, request: Request):
        return candidates(db, auth(request), ident)

    @app.post('/api/visits/{ident}/link-inspection')
    def link_inspection(ident: str, body: LinkInspection, request: Request):
        return link(db, auth(request, True), ident, body)
