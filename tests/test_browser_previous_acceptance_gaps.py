"""Bounded independent-review acceptance cells; shipped shell, synthetic API only."""
import json
import pytest
from tests.test_browser_session_expiry_v70 import browser, shell_server  # noqa: F401
from tests.test_browser_workout_previous_provenance import _page, _source, _rows, GEOMETRY, OUT
from tests.browser_bounds import bounded


def _snapshots(page):
    return page.locator('.previous-value').evaluate_all("""bs=>bs.map(b=>({
        values:[b.dataset.weightKg,b.dataset.reps],origins:[b.dataset.weightSource,b.dataset.repsSource],
        text:b.textContent,name:b.getAttribute('aria-label'),caption:document.getElementById(b.getAttribute('aria-describedby')).textContent
    }))""")


@pytest.mark.parametrize('latest_date', ['2099-12-31', None, 'malformed-date'])
def test_backdated_mixed_history_conflicting_target_and_failure(browser, shell_server, latest_date):
    page,state=_page(browser,shell_server)
    try:
        # API exposes no per-index dates: these indices intentionally represent
        # different synthetic sessions; never attach latest_date to either one.
        page.evaluate("""date=>{
            document.querySelector('#workout-date').value='2001-01-01';
            exerciseLibrary=[{name:'Row',latest_date:date,latest_sets:[
                {set_index:1,weight_kg:50,reps:8}, {set_index:2,weight_kg:30,reps:4}]}];
            addExerciseGroup('Row',2);
        }""",latest_date)
        before=_snapshots(page)
        assert [s['values'] for s in before]==[['50','8'],['30','4']]
        assert all(s['origins']==['recorded','recorded'] and s['caption']=='Previous: from recorded history' for s in before)
        for snapshot,weight,reps in zip(before,[50,30],[8,4]):
            assert snapshot['name']==f'Use previous values: {weight} kg from recorded history; {reps} reps from recorded history'
        targets=[]
        def available(route,request):
            targets.append(request.url)
            route.fulfill(status=200,content_type='application/json',body=json.dumps({'targets':[{
                'exercise':'Row','available':True,'kind':'progress','target_display':'99 kg × 12','rationale':'Synthetic conflict',
                'history_count':2,'source':{'date':'2020-12-31'}}]}))
        page.route('**/api/workouts/targets?**',available)
        page.evaluate(bounded('() => refreshSuggestedTargets()'))
        assert ' '.join(page.locator('.suggested-pill').inner_text().split())=='99 × 12'  # S35: SVG arrow
        assert '99 kg × 12' in page.locator('.suggested-pill').get_attribute('aria-label')
        assert 'date=2001-01-01' in targets[-1]
        assert _snapshots(page)==before
        page.route('**/api/workouts/targets?**',lambda route:route.fulfill(status=503,content_type='application/json',body='{"detail":"Synthetic unavailable"}'))
        page.evaluate(bounded('() => refreshSuggestedTargets()'))
        assert page.locator('.suggested-next').count()==0
        assert _snapshots(page)==before
        checkpoint=len(state['requests'])
        for index,(weight,reps) in enumerate([(50,8),(30,4)]):
            row=page.locator('.set-row').nth(index)
            row.locator('.set-weight').evaluate('n=>setWorkoutWeightInputFromKg(n,77)')
            row.locator('.set-reps').evaluate("n=>{n.value='19'}")
            row.locator('.previous-value').click()
            assert row.locator('.set-weight').input_value()==str(weight)
            assert row.locator('.set-reps').input_value()==str(reps)
        assert _snapshots(page)==before
        assert state['requests'][checkpoint:]==[]
        assert not state['external']
        assert all(m in ('GET','HEAD') for m,_ in state['requests'])
    finally:
        page.close()


def test_real_rename_retains_snapshot_only_existing_put(browser,shell_server):
    page,state=_page(browser,shell_server)
    try:
        page.evaluate("""()=>{
            exerciseLibrary=[{name:'Row',latest_sets:[{set_index:1,weight_kg:50,reps:8}]}];
            workoutTemplates=[];addExerciseGroup('Row',1);
            window.savedPrevious=document.querySelector('.previous-value');
            window.savedSource=document.getElementById(savedPrevious.getAttribute('aria-describedby'));
        }""")
        before=_snapshots(page)
        puts=[]
        def rename(route,request):
            puts.append((request.method,request.post_data_json))
            route.fulfill(status=200,content_type='application/json',body='{"templates":[]}')
        page.route('**/api/exercises/rename',rename)
        # Real rename reloads the library. Its newly conflicting values must not
        # replace the old row's frozen captured values or provenance.
        page.route('**/api/exercises',lambda route:route.fulfill(status=200,content_type='application/json',body=json.dumps({'exercises':[{'name':'Renamed row','latest_sets':[{'set_index':1,'weight_kg':99,'reps':19}]}]})))
        page.route('**/api/workouts/targets?**',lambda route:route.fulfill(status=200,content_type='application/json',body='{"targets":[]}'))
        page.on('dialog',lambda dialog:dialog.accept('Renamed row'))
        checkpoint=len(state['requests'])
        page.locator('.exercise-menu-toggle').click()  # S35: Rename is behind ⋯
        page.locator('.rename-exercise').click()
        page.wait_for_function("!templateMutationPending && document.querySelector('.exercise-block').dataset.exercise==='Renamed row'")
        page.wait_for_function("exerciseLibrary[0]?.latest_sets?.[0]?.weight_kg===99")
        assert puts==[('PUT',{'old_name':'Row','new_name':'Renamed row'})]
        assert [m for m,_ in state['requests'][checkpoint:] if m not in ('GET','HEAD')]==['PUT']
        assert _snapshots(page)==before
        assert page.evaluate("savedPrevious===document.querySelector('.previous-value') && savedSource===document.getElementById(savedPrevious.getAttribute('aria-describedby'))")
        checkpoint=len(state['requests'])
        row=page.locator('.set-row')
        row.locator('.set-weight').evaluate('n=>setWorkoutWeightInputFromKg(n,77)')
        row.locator('.set-reps').evaluate("n=>{n.value='19'}")
        row.locator('.previous-value').click()
        assert row.locator('.set-weight').input_value()=='50'
        assert row.locator('.set-reps').input_value()=='8'
        assert _snapshots(page)==before
        assert state['requests'][checkpoint:]==[]
        assert not state['external']
    finally:
        page.close()


@pytest.mark.parametrize('theme',['light','dark'])
def test_short_landscape_long_name_last_row_keyboard_clearance(browser,shell_server,theme):
    page,state=_page(browser,shell_server)
    try:
        page.set_viewport_size({'width':640,'height':360})
        page.emulate_media(color_scheme=theme)
        assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches") is (theme=='dark')
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()")==('#08080a' if theme=='dark' else '#f5f5f7')
        _rows(page)
        page.evaluate("""()=>{
            updateExerciseNameInDom('Row','Single arm cable supported rotational row with a deliberately long exercise name');
            const group=document.querySelector('.exercise-block');
            for(let i=0;i<8;i++) addSetToGroup(group,group.dataset.exercise,{weight_kg:50,reps:8},'draft');
        }""")
        before=_snapshots(page)
        geometry=page.evaluate(GEOMETRY)
        assert geometry['documentWidth']<=geometry['viewport']
        for row in geometry['rows']:
            assert row['caption']['height'] == 0
            for element in [row['controls'][1]]:
                for word in element['words']:
                    assert word['fragments']==1
                    assert element['left']-.75<=word['left'] and word['right']<=element['right']+.75
        # Native Tab enters the final row from the preceding remove control;
        # no scrollIntoView or hidden-navigation workaround manufactures clearance.
        # Ledger slice 3: the per-set minus lives behind the exercise's
        # "Edit sets" toggle, so reveal it before reaching for it.
        page.locator('.exercise-block .exercise-menu-toggle').first.click()  # S35: behind ⋯
        page.locator('.exercise-block .edit-sets').first.click()
        page.locator('.set-row').nth(-2).locator('.remove-set').focus()
        page.keyboard.press('Tab')
        b=page.locator('.previous-value').last
        assert b.evaluate('n=>n===document.activeElement && n.matches(":focus-visible")')
        focus=b.evaluate("""n=>{
            const r=n.getBoundingClientRect(),nav=document.querySelector('.tab-nav'),nr=nav.getBoundingClientRect(),s=getComputedStyle(n);
            const top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
            return {top:r.top,bottom:r.bottom,navTop:nr.top,navPosition:getComputedStyle(nav).position,
                hit:top===n||n.contains(top),outlineStyle:s.outlineStyle,outlineWidth:parseFloat(s.outlineWidth)};
        }""")
        assert focus['navPosition']=='fixed'
        assert focus['top']>=focus['outlineWidth'] and focus['bottom']+focus['outlineWidth']<=focus['navTop']
        assert focus['hit'] and focus['outlineStyle']!='none' and focus['outlineWidth']>0
        page.keyboard.press('Shift+Tab')
        assert page.locator('.set-row').nth(-2).locator('.remove-set').evaluate('n=>n===document.activeElement')
        page.keyboard.press('Tab')
        b.press('Enter')
        assert b.evaluate('n=>n===document.activeElement')
        assert _snapshots(page)==before
        assert page.locator('.set-done').count()==0
        OUT.mkdir(parents=True,exist_ok=True)
        (OUT/f'landscape-{theme}.json').write_text(json.dumps({'geometry':geometry,'focus':focus},indent=2))
        page.screenshot(path=str(OUT/f'landscape-{theme}.png'))
        assert not state['external']
        assert all(m in ('GET','HEAD') for m,_ in state['requests'])
    finally:
        page.close()
