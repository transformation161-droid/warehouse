"""Admin-only financial bindings/policies; existing 16 business tables unchanged."""
import json,os,re
from psycopg import sql
from .decision_version_schema import schema
POLICY=r"""
CREATE OR REPLACE FUNCTION statement_can_edit() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=ksu,pg_catalog AS $$
 SELECT coalesce(actor_role()='manager' OR (actor_role()='inspector' AND actor_id()=nullif(statement_bindings()->>'editor','')),false) $$;
CREATE OR REPLACE FUNCTION statement_is_owner() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=ksu,pg_catalog AS $$
 SELECT coalesce(actor_role()='manager' AND actor_id()=nullif(statement_bindings()->>'owner',''),false) $$;
CREATE OR REPLACE FUNCTION statement_access_version() RETURNS integer LANGUAGE sql IMMUTABLE AS $$ SELECT 1 $$;
CREATE OR REPLACE FUNCTION statement_row_identity(value text) RETURNS jsonb LANGUAGE sql IMMUTABLE AS $$
 SELECT jsonb_object_agg(k,CASE WHEN k IN ('quantity','cost','residual','reimbursable','reimbursed')
 THEN coalesce(to_jsonb(nullif($1::jsonb->>k,'')::numeric),'null'::jsonb)
 ELSE coalesce($1::jsonb->k,'null'::jsonb) END)
 FROM unnest(ARRAY['decisionType','toolType','quantity','cost','residual','reason','caseCategory','investigation','decision','reimbursable','reimbursed','responsible','comment']) k $$;
CREATE OR REPLACE FUNCTION statement_was_deleted(value text,site text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=ksu,pg_catalog AS $$
 SELECT EXISTS(SELECT 1 FROM decision_versions v CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(v.summary_json::jsonb->'items')='array' THEN v.summary_json::jsonb->'items' ELSE '[]'::jsonb END) i
 WHERE v.summary_json::jsonb->>'kind'='statement-delete'
 AND NOT EXISTS(SELECT 1 FROM decision_versions r WHERE r.summary_json::jsonb->>'kind'='statement-restore' AND r.summary_json::jsonb->>'restoresOperation'=v.summary_json::jsonb->>'operation')
 AND i->>'site_id'=site AND i->'data'->>'date'=$1::jsonb->>'date'
 AND btrim(i->'data'->>'document')=btrim($1::jsonb->>'document')
 AND (v.summary_json::jsonb->>'scope'='statement' OR i->'data'->>'sourceId'=$1::jsonb->>'sourceId'
 OR statement_row_identity((i->'data')::text)=statement_row_identity($1) OR i->'sourceAliases' ? ($1::jsonb->>'sourceId'))) $$;
CREATE OR REPLACE FUNCTION statement_version_security() RETURNS trigger LANGUAGE plpgsql SET search_path=ksu,pg_catalog AS $$
DECLARE kind text:=NEW.summary_json::jsonb->>'kind'; BEGIN
 IF kind IN ('statement-delete','statement-restore') AND NOT statement_is_owner() THEN RAISE EXCEPTION 'owner binding required' USING ERRCODE='42501'; END IF;
 IF kind LIKE 'statement-%' AND NOT statement_can_edit() THEN RAISE EXCEPTION 'financial binding required' USING ERRCODE='42501'; END IF;
 IF NEW.number>1 AND actor_role()='inspector' AND kind IS DISTINCT FROM 'statement-edit' THEN RAISE EXCEPTION 'inspector may append edits only' USING ERRCODE='42501'; END IF;
 RETURN NEW; END $$;
DROP TRIGGER IF EXISTS statement_version_security ON decision_versions;
CREATE TRIGGER statement_version_security BEFORE INSERT ON decision_versions FOR EACH ROW EXECUTE FUNCTION statement_version_security();
CREATE OR REPLACE FUNCTION statement_record_security() RETURNS trigger LANGUAGE plpgsql SET search_path=ksu,pg_catalog AS $$
DECLARE v record; item jsonb; n jsonb:=NEW.data::jsonb; BEGIN
 FOR v IN SELECT * FROM decision_versions WHERE import_hash=NEW.import_hash AND author_id=actor_id() LOOP
  IF v.summary_json::jsonb->>'kind'='statement-edit' AND EXISTS(SELECT 1 FROM jsonb_array_elements(v.summary_json::jsonb->'changes') c
    WHERE c->>'newId'=NEW.id AND c->>'oldId' IS NOT NULL AND EXISTS(SELECT 1 FROM decision_retirements x WHERE x.record_id=c->>'oldId' AND x.version_id=v.id)) THEN RETURN NEW; END IF;
  IF v.summary_json::jsonb->>'kind'='statement-restore' THEN
   IF NOT statement_is_owner() THEN RAISE EXCEPTION 'owner binding required' USING ERRCODE='42501'; END IF;
   FOR item IN SELECT * FROM jsonb_array_elements(v.summary_json::jsonb->'items') LOOP
    IF item->>'id'=n->>'_restoresId' AND item->>'site_id'=NEW.site_id
    AND ((item->'data')-'_restoresId'-'_restoreOperation')=(n-'_restoresId'-'_restoreOperation') THEN RETURN NEW; END IF;
   END LOOP;
   RAISE EXCEPTION 'restore snapshot mismatch' USING ERRCODE='23514';
  END IF;
 END LOOP;
 IF statement_was_deleted(NEW.data,NEW.site_id) THEN RAISE EXCEPTION 'previously deleted; owner restore required' USING ERRCODE='42501'; END IF;
 RETURN NEW; END $$;
DROP TRIGGER IF EXISTS statement_record_security ON decision_records;
CREATE TRIGGER statement_record_security BEFORE INSERT ON decision_records FOR EACH ROW EXECUTE FUNCTION statement_record_security();
CREATE OR REPLACE FUNCTION statement_replacement_security() RETURNS trigger LANGUAGE plpgsql SET search_path=ksu,pg_catalog AS $$
DECLARE o jsonb; n jsonb; BEGIN
 IF NEW.replaces_id IS NOT NULL THEN
 SELECT data::jsonb INTO o FROM decision_records WHERE id=NEW.replaces_id;
 SELECT data::jsonb INTO n FROM decision_records WHERE id=NEW.record_id;
 IF (o->>'sourceId',o->>'date',btrim(o->>'document')) IS DISTINCT FROM (n->>'sourceId',n->>'date',btrim(n->>'document')) THEN RAISE EXCEPTION 'immutable source identity' USING ERRCODE='23514'; END IF;
 END IF; RETURN NEW; END $$;
DROP TRIGGER IF EXISTS statement_replacement_security ON decision_entries;
CREATE TRIGGER statement_replacement_security BEFORE INSERT ON decision_entries FOR EACH ROW EXECUTE FUNCTION statement_replacement_security();
CREATE OR REPLACE FUNCTION statement_retirement_security() RETURNS trigger LANGUAGE plpgsql SET search_path=ksu,pg_catalog AS $$
DECLARE s jsonb; BEGIN
 SELECT summary_json::jsonb INTO s FROM decision_versions WHERE id=NEW.version_id;
 IF s->>'kind'='statement-delete' AND statement_is_owner() AND EXISTS(SELECT 1 FROM jsonb_array_elements(s->'items') i WHERE i->>'id'=NEW.record_id AND i->>'site_id'=NEW.site_id) THEN RETURN NEW; END IF;
 IF NOT EXISTS(SELECT 1 FROM decision_entries e WHERE e.replaces_id=NEW.record_id AND e.version_id=NEW.version_id AND e.site_id=NEW.site_id) THEN RAISE EXCEPTION 'retirement requires replacement or owner deletion' USING ERRCODE='42501'; END IF;
 RETURN NEW; END $$;
DROP TRIGGER IF EXISTS statement_retirement_security ON decision_retirements;
CREATE CONSTRAINT TRIGGER statement_retirement_security AFTER INSERT ON decision_retirements DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION statement_retirement_security();
ALTER POLICY imports_read ON imports USING(actor_role()='manager' OR actor_id=ksu.actor_id() OR statement_can_edit());
"""
def apply(con,owner=None,editor=None):
    con.execute('select pg_advisory_xact_lock(170009)');con.execute('set local search_path=ksu,pg_catalog')
    exists=con.execute("select to_regprocedure('ksu.statement_bindings()')").fetchone()[0]
    if owner is not None or editor is not None or not exists:
        values={'owner':owner or '','editor':editor or ''}
        for k,role in [('owner','manager'),('editor','inspector')]:
            if values[k] and not con.execute('select 1 from users where id=%s and active=1 and role=%s',(values[k],role)).fetchone():raise ValueError('Binding requires an active account with the required role')
        body='SELECT '+sql.Literal(json.dumps(values)).as_string(con)+'::jsonb'
        con.execute(sql.SQL("CREATE OR REPLACE FUNCTION statement_bindings() RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=ksu,pg_catalog AS {}").format(sql.Literal(body)))
    con.execute(POLICY)
    definitions=schema(True)
    for table in ('decision_documents','decision_versions','decision_entries','decision_retirements'):
        command=re.search(r'CREATE FUNCTION '+table+r'_guard\(\).*?\$\$;',definitions,re.S).group(0).replace('CREATE FUNCTION','CREATE OR REPLACE FUNCTION',1)
        command=command.replace("coalesce(actor_role(),'')<>'manager'","NOT statement_can_edit()").replace("actor_role()<>'manager'","NOT statement_can_edit()").replace("actor_role()='manager'","statement_can_edit()")
        con.execute(command)
    for f in ('statement_bindings()','statement_can_edit()','statement_is_owner()','statement_access_version()','statement_version_security()','statement_record_security()','statement_replacement_security()','statement_retirement_security()','statement_was_deleted(text,text)','statement_row_identity(text)'):
        con.execute('REVOKE ALL ON FUNCTION '+f+' FROM PUBLIC')
def main():
    import argparse
    from pathlib import Path
    from .pg_transport import connect,validate_transport
    from .statement_access import binding
    from .pg_admin import grant_runtime,fingerprints
    p=argparse.ArgumentParser()
    p.add_argument('--accounts',action='store_true');p.add_argument('--check',action='store_true');p.add_argument('--bindings');p.add_argument('--output')
    args=p.parse_args()
    if args.accounts:
        dsn=os.environ['KSU_PG_ADMIN_DSN'];validate_transport(dsn)
        try:
            with connect(dsn) as con:
                if not con.execute("select pg_has_role(current_user,nspowner,'USAGE') and has_schema_privilege('ksu','CREATE') from pg_namespace where nspname='ksu'").fetchone()[0]:raise PermissionError()
                binding=con.execute("select ksu.statement_bindings()").fetchone()[0] if con.execute("select to_regprocedure('ksu.statement_bindings()')").fetchone()[0] else {}
                rows=con.execute("select id,name,role from ksu.users where active=1 and role in ('manager','inspector') order by role,id").fetchall()
            if not args.output:raise ValueError()
            Path(args.output).write_text(json.dumps({'accounts':[dict(zip(('id','name','role'),r)) for r in rows],'bindings':binding}))
            print('{"accounts_saved_privately":true}')
            return
        except Exception as error:raise SystemExit('PG_STATEMENT_ACCOUNTS_REFUSED type='+type(error).__name__) from None
    values=json.loads(Path(args.bindings).read_text()) if args.bindings else {'owner':binding('owner',True),'editor':binding('editor',True)}
    if set(values)!={'owner','editor'} or any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',v) for v in values.values()) or values['owner']==values['editor']:
        raise SystemExit('PG_STATEMENT_BINDINGS_INVALID')
    dsn=os.environ['KSU_PG_ADMIN_DSN'];validate_transport(dsn)
    try:
        with connect(dsn) as con:
            con.execute("set local search_path=ksu,pg_catalog")
            con.execute("set local lock_timeout='15s'");con.execute("set local statement_timeout='120s'")
            if not con.execute("select pg_has_role(current_user,nspowner,'USAGE') and has_schema_privilege('ksu','CREATE') from pg_namespace where nspname='ksu'").fetchone()[0]:raise PermissionError('Schema administration required')
            for k,role in [('owner','manager'),('editor','inspector')]:
                if not con.execute('select 1 from users where id=%s and active=1 and role=%s',(values[k],role)).fetchone():raise ValueError('Binding role or activation mismatch')
            for table in ('users','records','decision_records','decision_versions','decision_entries','decision_retirements','imports'):
                con.execute('select 1 from '+table+' limit 0')
            installed=bool(con.execute("select to_regprocedure('ksu.statement_access_version()')").fetchone()[0])
            existing=con.execute("select statement_bindings()").fetchone()[0] if installed else None
            if installed and any(existing.values()) and existing!=values:raise ValueError('Installed binding differs; explicit maintenance required')
            if not args.check and not (installed and existing==values):
                before=fingerprints(con,True)
                apply(con,values['owner'],values['editor']);grant_runtime(con,'ksu_runtime')
                if fingerprints(con,True)!=before:raise ValueError('Business data changed')
                installed=True
            if args.check:installed=installed and existing==values
            report={'ready':True,'bindings_valid':True,'installed':installed,'business_data_preserved':True}
        if args.output:Path(args.output).write_text(json.dumps(report)+'\n')
        print(json.dumps(report))
    except Exception as error:
        state=getattr(error,'sqlstate',None)
        raise SystemExit('PG_STATEMENT_REFUSED type='+type(error).__name__+' sqlstate='+(state if state and re.fullmatch('[A-Z0-9]{5}',state) else 'none')) from None
if __name__=='__main__':main()
