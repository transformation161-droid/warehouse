"""Issue47: real isolated PG17, actual PC/Android UI, durable browser profile."""
import argparse
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from PIL import Image,ImageDraw
import psycopg
import uvicorn
from playwright.sync_api import sync_playwright,expect
from tests.pg_environment import unused_port
from tests.writeoff_environment import pilot


def run(output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    port=unused_port();origin=f'http://127.0.0.1:{port}';checks={};errors=[]
    with pilot(origin) as (app,accounts,pg),tempfile.TemporaryDirectory(prefix='issue47-browser-') as tmp:
        root=Path(tmp);photo=root/'DEMO-photo.png'
        image=Image.new('RGB',(480,280),'#d9e8ef');draw=ImageDraw.Draw(image)
        draw.rectangle((50,85,420,145),fill='#30485b');draw.text((65,180),'DEMO - synthetic tool photo',fill='black');image.save(photo)
        def counts():
            with psycopg.connect(pg['source']['admin']) as con:
                return tuple(con.execute("select (select count(*) from ksu.records where collection='findings'),(select count(*) from ksu.media)").fetchone())
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error',access_log=False))
        thread=threading.Thread(target=server.run,daemon=True);thread.start()
        for _ in range(100):
            if server.started:break
            time.sleep(.1)
        else:raise AssertionError('Synthetic app did not start')
        try:
            with sync_playwright() as p:
                launch={'headless':True}
                if os.getenv('CHROMIUM_EXECUTABLE'):launch['executable_path']=os.environ['CHROMIUM_EXECUTABLE']
                profile=root/'pc-profile'
                ctx=p.chromium.launch_persistent_context(str(profile),viewport={'width':1440,'height':1000},**launch)
                page=ctx.pages[0];page.on('pageerror',lambda e:errors.append(str(e)))
                def login(role):
                    page.goto(origin)
                    page.locator('#login-form, .workspace').first.wait_for(state='visible',timeout=15000)
                    if page.locator('.workspace').count() and page.evaluate('sessionUser?.username')!=role:
                        page.locator('[data-action=logout]').click();expect(page.locator('#login-form')).to_be_visible()
                    if page.locator('#username').count():
                        page.locator('#username').fill(role);page.locator('#password').fill(accounts[role]['password'])
                        page.locator('#login-form button').click()
                    expect(page.locator('.workspace')).to_be_visible()
                def new():
                    page.evaluate("navTo('findings')");page.locator('[data-action=add-finding]').click()
                    page.wait_for_function("() => document.querySelector('#finding-form') || document.querySelector('[data-fd-new]')")
                    if page.locator('[data-fd-new]').count():page.locator('[data-fd-new]').click()
                    expect(page.locator('#finding-form')).to_be_visible()
                def saved():
                    expect(page.locator('[data-fd-status]')).to_contain_text('Черновик сохранён',timeout=15000)
                def resume(title):
                    page.evaluate("navTo('findings')");page.locator('[data-action=add-finding]').click()
                    expect(page.locator('.modal')).to_contain_text('Черновики нарушений')
                    if not (output/'draft-picker.png').exists():page.screenshot(path=str(output/'draft-picker.png'))
                    row=page.locator('.modal article').filter(has_text=title)
                    expect(row).to_have_count(1);row.locator('[data-fd-continue]').click()
                    expect(page.locator('#finding-form')).to_be_visible()
                def docs():
                    return page.evaluate("""() => new Promise((ok,no)=>{
                        const r=indexedDB.open('ksu-finding-drafts-v1',1);r.onerror=()=>no('open');
                        r.onsuccess=()=>{const d=r.result,t=d.transaction('drafts'),q=t.objectStore('drafts').getAll();
                        t.oncomplete=()=>{d.close();ok(q.result.map(x=>({owner:x.owner,id:x.id,title:x.fields.title,request:x.request,photos:Object.keys(x.photos)})))}}})""")
                login('manager');initial=counts();assert initial==(0,0)
                new()
                values={'siteId':'s1','section':'Прочее','title':'ДЕМО · Черновик A','description':'ДЕМО · Описание отдельного нарушения','severity':'high','owner':'ДЕМО · Ответственный','dueDate':'2027-01-20','status':'closed','resolution':'ДЕМО · Устранено, проверено'}
                for key,value in values.items():
                    target=page.locator('#finding-form [name='+key+']')
                    if key in ('siteId','section','severity','status'):target.select_option(value)
                    else:target.fill(value)
                for kind in ('photo','evidence'):page.locator('[data-finding-upload='+kind+']').set_input_files(photo)
                expect(page.locator('[data-fd-preview] img')).to_have_count(2);saved()
                assert counts()==initial,'Draft text/photos must not write business data'
                checks['no_server_write_before_save']=True;print('PASS: no_server_write_before_save',flush=True)
                page.reload();expect(page.locator('.workspace')).to_be_visible();resume(values['title'])
                for key,value in values.items():expect(page.locator('#finding-form [name='+key+']')).to_have_value(value)
                expect(page.locator('[data-fd-preview] img')).to_have_count(2)
                checks['all_fields_and_two_photos_after_reload']=True;print('PASS: all_fields_and_two_photos_after_reload',flush=True)
                saved();page.screenshot(path=str(output/'desktop-draft.png'))
                page.locator('.modal').evaluate('e=>e.scrollTop=e.scrollHeight');page.screenshot(path=str(output/'desktop-photos.png'))
                # Real browser process close/relaunch, not storage_state (which omits IDB).
                page.locator('[data-action=close-modal]').first.click();ctx.close()
                ctx=p.chromium.launch_persistent_context(str(profile),viewport={'width':1440,'height':1000},**launch)
                page=ctx.pages[0];page.on('pageerror',lambda e:errors.append(str(e)));login('manager');resume(values['title'])
                expect(page.locator('[name=description]')).to_have_value(values['description'])
                expect(page.locator('[data-fd-preview] img')).to_have_count(2)
                checks['browser_process_restart']=True;print('PASS: browser_process_restart',flush=True)
                ctx.set_offline(True)
                page.locator('[name=description]').fill('ДЕМО · Изменено без сети');saved()
                page.locator('[data-action=save-finding]').click()
                expect(page.locator('[data-fd-status]')).to_contain_text('не сохранено на сервере')
                assert counts()==initial
                ctx.set_offline(False);page.reload();expect(page.locator('.workspace')).to_be_visible();resume(values['title'])
                expect(page.locator('[name=description]')).to_have_value('ДЕМО · Изменено без сети')
                checks['offline_edit_and_failed_submission_retained']=True;print('PASS: offline_edit_and_failed_submission_retained',flush=True)
                # A malformed 200 response is not a creation acknowledgement.
                ctx.route('**/api/changes',lambda r:r.fulfill(status=200,content_type='application/json',body='{}'))
                page.locator('[data-action=save-finding]').click()
                expect(page.locator('[data-fd-status]')).to_contain_text('Сервер не подтвердил')
                assert counts()[0]==0 and docs()
                ctx.unroute('**/api/changes')
                checks['malformed_success_cannot_clear_draft']=True;print('PASS: malformed_success_cannot_clear_draft',flush=True)
                # A definite server error retains the draft and stable request.
                ctx.route('**/api/changes',lambda r:r.fulfill(status=500,content_type='application/json',body='{"detail":"ДЕМО · Временная ошибка"}'))
                page.locator('[data-action=save-finding]').click()
                expect(page.locator('[data-fd-status]')).to_contain_text('Отправка не подтверждена')
                request=next(d['request'] for d in docs() if d['title']==values['title'])
                assert request and counts()[0]==0
                checks['server_error_keeps_draft']=True;print('PASS: server_error_keeps_draft',flush=True)
                ctx.unroute('**/api/changes')
                # Real server commit followed by a lost network response.
                requests=[]
                def lost(route):
                    requests.append(route.request.post_data_json);response=route.fetch();assert response.status==200;route.abort()
                ctx.route('**/api/changes',lost)
                page.locator('[data-action=save-finding]').click()
                expect(page.locator('[data-fd-status]')).to_contain_text('Отправка не подтверждена')
                assert counts()[0]==1
                ctx.unroute('**/api/changes')
                page.locator('[data-action=save-finding]').click()
                expect(page.locator('#finding-form')).to_have_count(0)
                assert counts()[0]==1 and not docs()
                assert requests==[request]
                checks['lost_success_reply_retry_no_duplicate_and_cleanup']=True;print('PASS: lost_success_reply_retry_no_duplicate_and_cleanup',flush=True)
                # Two drafts survive "Create new"; none is silently overwritten.
                new();page.locator('[name=title]').fill('ДЕМО · Приватный manager');saved()
                page.locator('[data-action=close-modal]').first.click()
                new();page.locator('[name=title]').fill('ДЕМО · Второй черновик');saved()
                assert len(docs())==2
                page.locator('[data-action=close-modal]').first.click()
                page.locator('[data-action=logout]').click();expect(page.locator('#login-form')).to_be_visible();login('inspector');new()
                expect(page.locator('[name=title]')).to_have_value('')
                page.locator('[name=title]').fill('ДЕМО · Приватный inspector');saved()
                page.locator('[data-action=close-modal]').first.click()
                page.locator('[data-action=logout]').click();login('manager');resume('ДЕМО · Приватный manager')
                expect(page.locator('[name=title]')).to_have_value('ДЕМО · Приватный manager')
                checks['account_isolation_and_create_new_preserves_previous']=True;print('PASS: account_isolation_and_create_new_preserves_previous',flush=True)
                # Explicit discard requires confirmation; declining keeps it.
                page.once('dialog',lambda d:d.dismiss());page.locator('[data-fd-delete]').click()
                expect(page.locator('#finding-form')).to_be_visible()
                page.once('dialog',lambda d:d.accept());page.locator('[data-fd-delete]').click()
                expect(page.locator('#finding-form')).to_have_count(0)
                assert len([d for d in docs() if d['owner']=='manager'])==1
                checks['delete_confirmation_and_cancel']=True;print('PASS: delete_confirmation_and_cancel',flush=True)

                # A real login in another tab must hide the previous account's form.
                resume('ДЕМО · Второй черновик')
                account_tab=ctx.new_page();account_tab.goto(origin)
                expect(account_tab.locator('.workspace')).to_be_visible()
                account_tab.locator('[data-action=logout]').click()
                expect(page.locator('#login-form')).to_be_visible()
                expect(page.locator('#finding-form')).to_have_count(0)
                account_tab.locator('#username').fill('inspector');account_tab.locator('#password').fill(accounts['inspector']['password'])
                account_tab.locator('#login-form button').click();expect(account_tab.locator('.workspace')).to_be_visible()
                assert 'Приватный manager' not in page.locator('body').inner_text()
                account_tab.close();page.goto(origin);expect(page.locator('.workspace')).to_be_visible()
                page.locator('[data-action=logout]').click();login('manager')
                checks['cross_tab_account_change_hides_form']=True;print('PASS: cross_tab_account_change_hides_form',flush=True)

                # Quota failure keeps the last durable version and visibly reports it.
                resume('ДЕМО · Второй черновик')
                page.evaluate("""() => {window.fdOriginalPut=IDBObjectStore.prototype.put;IDBObjectStore.prototype.put=function(...a){
                    if(this.transaction.db.name==='ksu-finding-drafts-v1')throw new DOMException('DEMO quota','QuotaExceededError');
                    return fdOriginalPut.apply(this,a)}}""")
                page.locator('[name=title]').fill('ДЕМО · Не сохранено из-за квоты')
                expect(page.locator('[data-fd-status]')).to_contain_text('Ошибка сохранения')
                assert any(d['title']=='ДЕМО · Второй черновик' for d in docs())
                page.locator('[data-action=close-modal]').first.click()
                expect(page.locator('#finding-form')).to_be_visible()
                expect(page.locator('[name=title]')).to_have_value('ДЕМО · Не сохранено из-за квоты')
                expect(page.locator('[data-fd-status]')).to_contain_text('Ошибка сохранения')
                page.evaluate('() => { IDBObjectStore.prototype.put=window.fdOriginalPut; }')
                page.locator('[name=title]').fill('ДЕМО · Второй черновик');saved()
                checks['quota_error_visible_and_previous_copy_intact']=True;print('PASS: quota_error_visible_and_previous_copy_intact',flush=True)
                # Same-account tabs: stale writes cannot replace a newer draft.
                page.locator('[data-action=close-modal]').first.click()
                other=ctx.new_page();other.goto(origin);expect(other.locator('.sidebar')).to_be_visible()
                other.locator('[data-nav=findings]').click();other.locator('[data-action=add-finding]').click()
                other.locator('.modal article').filter(has_text='ДЕМО · Второй черновик').locator('[data-fd-continue]').click()
                resume('ДЕМО · Второй черновик')
                page.locator('[name=description]').fill('ДЕМО · Победившая версия');saved()
                other.locator('[name=description]').fill('ДЕМО · Устаревшая версия')
                expect(other.locator('[data-fd-status]')).to_contain_text('другой вкладке')
                other.once('dialog',lambda d:d.accept());other.locator('[data-action=close-modal]').first.click()
                expect(other.locator('#finding-form')).to_have_count(0)
                checks['stale_tab_conflict_no_overwrite']=True;print('PASS: stale_tab_conflict_no_overwrite',flush=True)
                other.close();page.locator('[data-action=close-modal]').first.click()
                # Existing checklist autosave uses the original, separate database/key.
                page.evaluate("navTo('audits')");page.locator('[data-action=start-audit]').first.click()
                expect(page.locator('[data-answer]').first).to_be_visible(timeout=15000)
                question=page.locator('[data-answer]').first.get_attribute('data-answer')
                page.locator('[data-answer="'+question+'"][data-value=ok]').click()
                page.wait_for_timeout(1400)
                stored=page.evaluate("queueStore(null,true,'draft')")
                assert stored and stored['data']['answers'][question]['status']=='ok'
                page.reload();expect(page.locator('[data-answer="'+question+'"][data-value=ok]')).to_have_class(__import__('re').compile('active'))
                assert len([d for d in docs() if d['owner']=='manager'])==1
                checks['existing_checklist_autosave_and_restore_unchanged']=True;print('PASS: existing_checklist_autosave_and_restore_unchanged',flush=True)
                # Leave the checklist untouched, close this browser, use an Android profile.
                ctx.close()
                ctx=p.chromium.launch_persistent_context(str(root/'android-profile'),viewport={'width':412,'height':915},is_mobile=True,has_touch=True,
                    user_agent='Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36',**launch)
                page=ctx.pages[0];page.on('pageerror',lambda e:errors.append(str(e)));login('inspector');new()
                page.locator('[name=title]').fill('ДЕМО · Android черновик')
                page.locator('[name=description]').fill('ДЕМО · Работа с телефона')
                page.locator('[data-finding-upload=photo]').set_input_files(photo)
                expect(page.locator('[data-fd-preview] img')).to_have_count(1);saved()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+2')
                page.screenshot(path=str(output/'android-draft.png'))
                page.locator('.modal').evaluate('e=>e.scrollTop=e.scrollHeight')
                expect(page.locator('[data-fd-delete]')).to_be_visible()
                page.screenshot(path=str(output/'android-photos.png'))
                page.reload();expect(page.locator('.workspace')).to_be_visible();resume('ДЕМО · Android черновик')
                expect(page.locator('[data-fd-preview] img')).to_have_count(1)
                # Double activation never creates two records.
                before=counts()[0];page.locator('[data-action=save-finding]').dblclick()
                expect(page.locator('#finding-form')).to_have_count(0);assert counts()[0]==before+1
                checks['android_touch_reload_photos_and_double_submit']=True;print('PASS: android_touch_reload_photos_and_double_submit',flush=True)
                assert not errors,errors
                ctx.close()
        finally:server.should_exit=True;thread.join(timeout=10)
    result={'passed':True,'postgresql17':True,'source':'synthetic only','checks':checks,'browser_errors':errors}
    (output/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',required=True);run(parser.parse_args().output)
