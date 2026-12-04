"""Large, explicitly synthetic release fixtures; no production files or credentials."""
import io
import json
import os
import time

from PIL import Image
import psycopg


def populate(dsn,manager_id):
    """Use normal triggers/constraints, retain all 16 tables and real password hashes."""
    stamp='2026-12-04T00:00:00.000Z';started=time.monotonic()
    with psycopg.connect(dsn) as con:
        con.execute('set local search_path=ksu,pg_catalog')
        con.execute("select set_config('ksu.actor',%s,true)",(manager_id,))
        with con.cursor().copy('copy ksu.media(id,site_id,author_id,content,thumbnail,created_at) from stdin') as copy:
            for index in range(48):
                image=Image.frombytes('RGB',(1024,1024),os.urandom(1024*1024*3))
                full=io.BytesIO();image.save(full,format='JPEG',quality=90)
                image.thumbnail((96,96));thumb=io.BytesIO();image.save(thumb,format='JPEG',quality=80)
                copy.write_row(('synthetic-volume-photo-'+str(index),'qa-site',manager_id,full.getvalue(),thumb.getvalue(),stamp))
        with con.cursor().copy('copy ksu.records(collection,id,data,author_id,site_id,version,created_at,updated_at) from stdin') as copy:
            for index in range(12000):
                data={'siteId':'qa-site','title':'СИНТЕТИКА · Объём '+str(index),'description':os.urandom(512).hex(),
                      'status':'open','severity':'medium','photo':'/api/media/synthetic-volume-photo-'+str(index%48)}
                copy.write_row(('findings','synthetic-volume-'+str(index),json.dumps(data,ensure_ascii=False),manager_id,'qa-site',1,stamp,stamp))
        with con.cursor().copy('copy ksu.audit(at,actor_id,collection,record_id,operation,after_json) from stdin') as copy:
            for index in range(50000):
                data={'synthetic':True,'description':os.urandom(512).hex(),'revision':index}
                copy.write_row((stamp,manager_id,'findings','synthetic-volume-'+str(index%12000),'update',json.dumps(data)))
            # Representative TOAST/large history snapshots, not only narrow rows.
            for index in range(4):
                copy.write_row((stamp,manager_id,'findings','synthetic-volume-'+str(index),'update',
                    json.dumps({'synthetic_large_snapshot':os.urandom(1024*1024).hex()})))
        rows={table:con.execute('select count(*) from ksu.'+table).fetchone()[0] for table in ('audit','records','media')}
        logical={table:con.execute('select coalesce(sum(octet_length(after_json)),0) from ksu.audit').fetchone()[0] if table=='audit'
                 else con.execute('select coalesce(sum(octet_length(data)),0) from ksu.records').fetchone()[0] if table=='records'
                 else con.execute('select coalesce(sum(octet_length(content)+octet_length(thumbnail)),0) from ksu.media').fetchone()[0]
                 for table in rows}
        physical={table:con.execute('select pg_total_relation_size(%s)',('ksu.'+table,)).fetchone()[0] for table in rows}
    assert rows['audit']>=62004 and rows['records']>=12000 and rows['media']==48
    assert logical['audit']>=64*1024*1024 and logical['records']>=12*1024*1024 and logical['media']>=40*1024*1024
    return {'synthetic_only':True,'rows':rows,'logical_bytes':logical,'relation_bytes':physical,'seed_seconds':round(time.monotonic()-started,3)}
