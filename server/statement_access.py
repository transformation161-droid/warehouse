"""Explicit server/admin account bindings; no login/name inference."""
import os,re,json
from fastapi import HTTPException
def binding(kind,strict=False):
    value=os.getenv('KSU_WRITEOFF_'+kind.upper()+'_ID','').strip()
    if value and not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',value):
        if strict:raise ValueError('Invalid financial account ID')
        return ''
    return value
def capabilities(db,actor,con=None):
    if con is None:
        with db.connect(actor) as c:return capabilities(db,actor,c)
    u=con.execute('select role,active from users where id=?',(actor['id'],)).fetchone()
    role=u['role'] if u and u['active'] else ''
    owner=binding('owner');editor=binding('editor')
    if db.backend=='postgresql':
        bound=con.execute('select statement_bindings()').fetchone()[0]
        if isinstance(bound,str):bound=json.loads(bound)
        owner=owner if owner and owner==bound.get('owner') else ''
        editor=editor if editor and editor==bound.get('editor') else ''
    return {'edit':role=='manager' or role=='inspector' and bool(editor) and actor['id']==editor,
            'owner':role=='manager' and bool(owner) and actor['id']==owner}
def require_edit(db,actor,con=None):
    if not capabilities(db,actor,con)['edit']:raise HTTPException(403,'Изменение списаний недоступно этой учётной записи')
def require_owner(db,actor,con=None):
    if not capabilities(db,actor,con)['owner']:raise HTTPException(403,'Удаление и восстановление доступны только личной учётной записи владельца')
