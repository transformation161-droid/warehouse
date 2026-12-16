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
 THEN coalesce(to_jsonb(nullif(value::jsonb->>k,'')::numeric),'null'::jsonb)
 ELSE coalesce(value::jsonb->k,'null'::jsonb) END)
 FROM unnest(ARRAY['decisionType','toolType','quantity','cost','residual','reason','caseCategory','investigation','decision','reimbursable','reimbursed','responsible','comment']) k $$;
CREATE OR REPLACE FUNCTION statement_was_deleted(value text,site text) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path=ksu,pg_catalog AS $$
 SELECT EXISTS(SELECT 1 FROM decision_versions v CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN jsonb_typeof(v.summary_json::jsonb->'items')='array' THEN v.summary_json::jsonb->'items' ELSE '[]'::jsonb END) i
 WHERE v.summary_json::jsonb->>'kind'='statement-delete'
 AND NOT EXISTS(SELECT 1 FROM decision_versions r WHERE r.summary_json::jsonb->>'kind'='statement-restore' AND r.summary_json::jsonb->>'restoresOperation'=v.summary_json::jsonb->>'operation')
 AND i->>'site_id'=site AND i->'data'->>'date'=value::jsonb->>'date'
 AND btrim(i->'data'->>'document')=btrim(value::jsonb->>'document')
 AND (v.summary_json::jsonb->>'scope'='statement' OR i->'data'->>'sourceId'=value::jsonb->>'sourceId'
 OR statement_row_identity((i->'data')::text)=statement_row_identity(value) OR i->'sourceAliases' ? (value::jsonb->>'sourceId'))) $$;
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
    AND (item->'data'-'_restoresId'-'_restoreOperation')=(n-'_restoresId'-'_restoreOperation') THEN RETURN NEW; END IF;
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
    from .pg_transport import connect,validate_transport
    from .statement_access import binding
    from .pg_admin import grant_runtime,fingerprints
    dsn=os.environ['KSU_PG_ADMIN_DSN'];validate_transport(dsn)
    try:
        with connect(dsn) as con:
            con.execute("set local lock_timeout='15s'");con.execute("set local statement_timeout='120s'")
            before=fingerprints(con,True)
            apply(con,binding('owner'),binding('editor'));grant_runtime(con,'ksu_runtime')
            if fingerprints(con,True)!=before:raise ValueError('Business data changed')
        print(json.dumps({'policy':1,'business_data_preserved':True}))
    except Exception as error:raise SystemExit('Writeoff policy upgrade refused: '+type(error).__name__) from None
if __name__=='__main__':main()
