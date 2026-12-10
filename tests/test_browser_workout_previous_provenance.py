"""Shipped Previous provenance, synthetic loopback shell; no private API/data."""
from urllib.parse import urlparse
import pytest
from tests.test_browser_session_expiry_v70 import _route_api, browser, shell_server  # noqa: F401


def _page(browser, shell_server):
    page = browser.new_page(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True)
    state = {'expired': False, 'requests': [], 'external': []}
    page.on('request', lambda r: state['requests'].append((r.method, r.url)))
    _route_api(page, state)
    def contain(route, request):
        if urlparse(request.url).hostname not in ('127.0.0.1', 'localhost'):
            state['external'].append(request.url)
            route.abort()
        else:
            route.fallback()
    page.route('**/*', contain)
    page.goto(shell_server, wait_until='load')
    page.wait_for_selector('#app-card:not(.hidden)')
    page.locator('[data-target="workouts-panel"]').click()
    page.locator('#start-workout').click()
    page.evaluate("document.querySelector('#sets').replaceChildren()")
    return page, state


@pytest.mark.parametrize('context,source,caption,phrase', [
    ('historical-edit','historical-edit','from saved workout','loaded saved-workout value'),
    ('draft','draft','from resumed draft','resumed draft value'),
    (None,'supplied-unknown','source unknown','supplied value; original source unknown'),
    ('missing','unknown','source unknown','source unknown'),
])
@pytest.mark.parametrize('weight,reps', [(40,6),(None,0),(0,0)])
def test_context_full_aria_each_unit(browser, shell_server, context, source, caption, phrase, weight, reps):
    page, state = _page(browser, shell_server)
    try:
        page.evaluate("""({context,weight,reps})=>{
            exerciseLibrary=[];addExerciseGroup('Context row',0);
            addSetToGroup(document.querySelector('.exercise-block'),'Context row',{weight_kg:weight,reps},context);
            if(context==='missing') {
                const b=document.querySelector('.previous-value');
                delete b.dataset.weightSource;delete b.dataset.repsSource;
            }
        }""", dict(context=context,weight=weight,reps=reps))
        b = page.locator('.previous-value')
        for unit in ('kg','lb','kg'):
            page.evaluate('u=>setWorkoutWeightUnit(u)', unit)
            displayed = ('88.2' if unit=='lb' else '40') if weight==40 else '0'
            assert b.inner_text() == f'{displayed} {unit} × {reps}'
            assert _source(b) == (f'Previous: {caption}' if weight is not None else f'Previous — Load: not specified · Reps: {caption}')
            assert b.get_attribute('aria-label') == (
                f"Use previous values: {displayed + ' ' + unit if weight is not None else 'load not specified'} from {phrase}; {reps} reps from {phrase}")
            assert b.get_attribute('data-weight-kg') == (str(weight) if weight is not None else '')
            assert b.get_attribute('data-reps') == str(reps)
            assert b.get_attribute('data-weight-source') == (None if context=='missing' else source)
            assert b.get_attribute('data-reps-source') == (None if context=='missing' else source)
        assert not state['external']
        assert all(m in ('GET','HEAD') for m,_ in state['requests'])
    finally:
        page.close()


def _source(button):
    assert button.locator('..').locator('.previous-source').is_hidden()
    return button.evaluate("b => document.getElementById(b.getAttribute('aria-describedby'))?.textContent ?? ''")


def test_recorded_snapshot_has_source_caption(browser, shell_server):
    page, state = _page(browser, shell_server)
    try:
        page.evaluate("""() => {
            exerciseLibrary = [{name:'ROW',latest_date:'2099-01-01',latest_sets:[{set_index:1,weight_kg:50,reps:8}]}];
            addExerciseGroup('row',1);
        }""")
        b = page.locator('.previous-value').first
        assert b.get_attribute('data-weight-kg') == '50'
        assert b.get_attribute('data-reps') == '8'
        assert _source(b) == 'Previous: from recorded history'
        assert b.get_attribute('aria-label') == 'Use previous values: 50 kg from recorded history; 8 reps from recorded history'
        assert b.evaluate("b => document.getElementById(b.getAttribute('aria-describedby')).parentElement === b.parentElement")
        assert not state['external']
        assert all(method in ('GET', 'HEAD') for method, _ in state['requests'])
    finally:
        page.close()


def test_per_field_precedence_and_absence_matrix(browser, shell_server):
    page, state = _page(browser, shell_server)
    try:
        receipts = page.evaluate("""() => {
            const cases = [
                [{}, {weight_kg:50,reps:8}, '50','8','recorded','recorded'],
                [{weight_kg:null,reps:null}, {weight_kg:50,reps:8}, '','8','supplied-unknown','recorded'],
                [{weight_kg:undefined,reps:undefined}, {weight_kg:50,reps:8}, '','8','supplied-unknown','recorded'],
                [{weight_kg:'',reps:''}, {weight_kg:50,reps:8}, '','','supplied-unknown','supplied-unknown'],
                [{weight_kg:0,reps:0}, {weight_kg:50,reps:8}, '0','0','supplied-unknown','supplied-unknown'],
                [{weight_kg:null,reps:0}, null, '','0','supplied-unknown','supplied-unknown'],
                [{weight_kg:null,reps:'0'}, null, '','0','supplied-unknown','supplied-unknown'],
                [{reps:4}, {weight_kg:50,reps:8}, '50','4','recorded','supplied-unknown'],
                [{weight_kg:12}, {weight_kg:50,reps:8}, '12','8','supplied-unknown','recorded'],
                [null, {weight_kg:50,reps:null}, '50','','recorded','unknown'],
                [null, {weight_kg:null,reps:8}, '','8','unknown','recorded'],
                [null, null, '','','unknown','unknown'],
                [null, {weight_kg:0,reps:0}, '0','0','recorded','recorded'],
            ];
            return cases.map(([values, latest, weight, reps, ws, rs], i) => {
                document.querySelector('#sets').replaceChildren();
                exerciseLibrary = [];
                addExerciseGroup('Row', 1);
                const group = document.querySelector('.exercise-block');
                setWorkoutWeightInputFromKg(group.querySelector('.set-weight'),22);
                group.querySelector('.set-reps').value='3';
                exerciseLibrary = latest ? [{name:'rOw',latest_sets:[{set_index:2,...latest}]}] : [];
                addSetToGroup(group,'ROW',values);
                const b = group.querySelectorAll('.previous-value')[1];
                const result={i,expected:[weight,reps,ws,rs],actual:[b.dataset.weightKg,b.dataset.reps,b.dataset.weightSource,b.dataset.repsSource],
                    caption:document.getElementById(b.getAttribute('aria-describedby')).textContent,
                    name:b.getAttribute('aria-label'),text:b.textContent,
                    inputs:[b.parentElement.querySelector('.set-weight').value,b.parentElement.querySelector('.set-reps').value]};
                const initial=b.textContent;
                result.units=['lb','kg'].map(unit=>{
                    setWorkoutWeightUnit(unit);
                    return {unit,text:b.textContent,name:b.getAttribute('aria-label'),
                        caption:document.getElementById(b.getAttribute('aria-describedby')).textContent,
                        origins:[b.dataset.weightSource,b.dataset.repsSource],
                        values:[b.dataset.weightKg,b.dataset.reps],
                        inputs:[canonicalWorkoutWeightForInput(b.parentElement.querySelector('.set-weight')),b.parentElement.querySelector('.set-reps').value]};
                });
                result.roundTrip=b.textContent===initial && b.dataset.weightKg===weight && b.dataset.reps===reps;
                return result;
            });
        }""")
        for r in receipts:
            assert r['actual'] == r['expected'], r
            assert r['roundTrip'], r
            weight, reps, ws, rs = r['expected']
            phrases = {'unknown':'source unknown', 'recorded':'recorded history', 'editor':'earlier set in this editor',
                       'supplied-unknown':'supplied value; original source unknown'}
            for after in r['units']:
                assert after['origins'] == [ws, rs]
                assert after['values'] == [weight, reps]
                assert after['caption'] == r['caption']
                displayed = {'50':'110.2','22':'48.5','12':'26.5','0':'0','':''}[weight] if after['unit']=='lb' else weight
                expected_name = 'No previous values available' if not weight and not reps else (
                    f"Use previous values: {displayed + ' ' + after['unit'] if weight else 'load not specified'} from {phrases[ws]}; "
                    f"{reps + ' reps' if reps else 'reps not specified'} from {phrases[rs]}")
                assert after['name'] == expected_name, after
                assert after['text'] == (f"{displayed or '0'} {after['unit']} × {reps or '0'}" if weight or reps else 'First time')
                assert after['inputs'] == [float(r['inputs'][0]) if r['inputs'][0] else None, r['inputs'][1]]
        assert receipts[1]['caption'] == 'Previous — Load: not specified · Reps: from recorded history'
        assert 'load not specified from supplied value; original source unknown' in receipts[1]['name']
        assert receipts[3]['caption'] == 'Previous: no values'
        for r in receipts[5:7]:
            assert r['text'] == '0 kg × 0'
            assert r['caption'] == 'Previous — Load: not specified · Reps: source unknown'
            assert 'load not specified' in r['name']
            assert '0 reps from supplied value' in r['name']
        assert not state['external']
        assert all(m in ('GET','HEAD') for m, _ in state['requests'])
    finally:
        page.close()


def test_editor_lookup_snapshot_lifetime_and_native_reuse(browser, shell_server):
    page, state = _page(browser, shell_server)
    try:
        page.evaluate("""() => {
            exerciseLibrary=[];
            addExerciseGroup('Row',1);
            addExerciseGroup('ROW',1);
            const rows=document.querySelectorAll('.set-row');
            setWorkoutWeightInputFromKg(rows[0].querySelector('.set-weight'),10);
            rows[0].querySelector('.set-reps').value='2';
            setWorkoutWeightInputFromKg(rows[1].querySelector('.set-weight'),22);
            rows[1].querySelector('.set-reps').value='3';
            // Reverse-DOM lookup includes the unfinished, duplicate matching group.
            addSetToGroup(document.querySelector('.exercise-block'),'row',{weight_kg:22,reps:3});
            window.snapshotButton=document.querySelectorAll('.previous-value')[1];
            window.snapshotCaption=document.getElementById(snapshotButton.getAttribute('aria-describedby'));
            rows[1].remove();
            setWorkoutWeightInputFromKg(rows[0].querySelector('.set-weight'),99);
            rows[0].querySelector('.set-reps').value='99';
            renumberSets(document.querySelector('.exercise-block'));
            updateExerciseNameInDom('row','Renamed row');
            setWorkoutWeightUnit('lb');setWorkoutWeightUnit('kg');
        }""")
        b = page.locator('.previous-value').nth(1)
        assert _source(b) == 'Previous: source unknown'
        assert b.get_attribute('data-weight-kg') == '22'
        assert b.get_attribute('data-reps') == '3'
        assert b.evaluate('b => b===snapshotButton && document.getElementById(b.getAttribute("aria-describedby"))===snapshotCaption')
        for done, key in [(False,'Enter'),(True,'Space')]:
            page.evaluate("""done=>{
                const row=snapshotButton.parentElement;
                row.classList.toggle('set-done',done);
                setWorkoutWeightInputFromKg(row.querySelector('.set-weight'),77);
                row.querySelector('.set-reps').value='11';
            }""", done)
            b.focus()
            b.press(key)
            assert b.evaluate('b=>b===document.activeElement')
            row = page.locator('.set-row').nth(1)
            assert row.locator('.set-weight').input_value() == '22'
            assert row.locator('.set-reps').input_value() == '3'
            assert ('set-done' in row.get_attribute('class')) is done
            assert _source(b) == 'Previous: source unknown'
        b.press('Tab')
        assert page.locator('.set-row').nth(1).locator('.set-weight').evaluate('n=>n===document.activeElement')
        assert page.locator('#workout-keypad').is_visible()
        assert all(m in ('GET','HEAD') for m, _ in state['requests'])
        assert not state['external']
    finally:
        page.close()


def test_lookup_exact_index_positional_and_unknown_metadata(browser, shell_server):
    page, _ = _page(browser, shell_server)
    try:
        result = page.evaluate("""() => {
            exerciseLibrary=[{name:'Row',latest_sets:[{set_index:2,weight_kg:20,reps:2},{set_index:9,weight_kg:90,reps:9}]}];
            addExerciseGroup('rOw',3);
            const buttons=[...document.querySelectorAll('.previous-value')];
            const selected=buttons.map(b=>[b.dataset.weightKg,b.dataset.reps,b.dataset.weightSource]);
            // Missing metadata is unknown, never implicitly recorded.
            delete buttons[0].dataset.weightSource;delete buttons[0].dataset.repsSource;
            renderPreviousSnapshot(buttons[0]);
            return {selected,caption:document.getElementById(buttons[0].getAttribute('aria-describedby')).textContent,
                name:buttons[0].getAttribute('aria-label')};
        }""")
        assert result['selected'] == [['','','unknown'],['20','2','recorded'],['','','unknown']]
        assert result['caption'] == 'Previous: no values'
        assert result['name'] == 'No previous values available'
    finally:
        page.close()


@pytest.mark.parametrize('historical', [False, True])
def test_saved_vs_resumed_draft_and_guard(browser, shell_server, historical):
    from tests.test_browser_workout_edit_state_v104 import WORKOUT
    page, state = _page(browser, shell_server)
    try:
        page.evaluate('w=>applyWorkoutToForm(w)', WORKOUT)
        buttons = page.locator('.previous-value')
        assert _source(buttons.nth(0)) == 'Previous — Load: not specified · Reps: from saved workout'
        assert _source(buttons.nth(1)) == 'Previous: from saved workout'
        assert 'loaded saved-workout value' in buttons.nth(0).get_attribute('aria-label')
        assert buttons.nth(0).inner_text() == '0 kg × 0'
        before = page.evaluate('workoutSets()')
        page.evaluate("""() => {
            workoutSaveOperation={historicalWorkoutEdit:true};
            document.querySelector('.set-reps').value='13';
            document.querySelector('.previous-value').click();
        }""")
        assert page.locator('.set-reps').first.input_value() == '13'
        page.evaluate("""historical=>{
            workoutSaveOperation=null;
            document.querySelector('.set-reps').value='0';
            saveWorkoutDraft();
            const draft=JSON.parse(localStorage.getItem(workoutDraftKey));
            draft.historicalWorkoutEdit=historical;
            if(!historical){draft.editingWorkoutId=null;draft.editingWorkoutRevision=null;}
            localStorage.setItem(workoutDraftKey,JSON.stringify(draft));
            window.beforeDraft=JSON.stringify(draft);
            restoreWorkoutDraft();
        }""", historical)
        assert _source(buttons.nth(0)) == 'Previous — Load: not specified · Reps: from saved workout'
        assert _source(buttons.nth(1)) == 'Previous: from saved workout'
        assert 'loaded saved-workout value' in buttons.nth(0).get_attribute('aria-label')
        assert page.evaluate('workoutSets()') == before
        assert page.evaluate('historicalWorkoutEdit') is historical
        assert page.evaluate("Object.keys(workoutSets()[0]).sort()") == ['done','exercise','notes','reps','rpe','set_index','weight_kg']
        assert page.evaluate("!localStorage.getItem(workoutDraftKey).includes('Source') && !localStorage.getItem(workoutDraftKey).includes('provenance')")
        # Capture timer and draft; wholly absent activation is exactly a no-op.
        empty = page.evaluate("""() => {
            exerciseLibrary=[];
            addExerciseGroup('Empty',0);
            addSetToGroup([...document.querySelectorAll('.exercise-block')].at(-1),'Empty',{weight_kg:null,reps:''},'draft');
            return {draft:localStorage.getItem(workoutDraftKey),rest:restEndTime};
        }""")
        assert _source(buttons.last) == 'Previous: no values'
        assert buttons.last.get_attribute('aria-label') == 'No previous values available'
        buttons.last.click()
        assert page.evaluate('localStorage.getItem(workoutDraftKey)') == empty['draft']
        assert page.evaluate('restEndTime') == empty['rest']
        assert all(m in ('GET','HEAD') for m, _ in state['requests'])
        assert not state['external']
    finally:
        page.close()


import hashlib
import json
import os
from pathlib import Path
OUT = Path(os.environ.get('PREVIOUS_PROVENANCE_EVIDENCE', '/tmp/previous-shipped-provenance'))
ROOT = Path(__file__).resolve().parents[1]

def _save(page, name, receipt):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f'{name}.json').write_text(json.dumps(receipt, indent=2))
    page.screenshot(path=str(OUT / f'{name}.png'), full_page=True)
    page.locator('.exercise-block').first.screenshot(path=str(OUT / f'{name}-rows.png'))


def _rows(page):
    # Row 1 recorded; row 2 library load/editor reps; row 3 supplied absence
    # and supplied reps (prototype Draft label); row 4 wholly supplied absence.
    page.evaluate("""() => {
        document.querySelector('#sets').replaceChildren();
        exerciseLibrary = [{name:'Row', latest_sets:[
            {set_index:1,weight_kg:50,reps:8},
            {set_index:2,weight_kg:50,reps:null}
        ]}];
        addExerciseGroup('Row',1);
        const group=document.querySelector('.exercise-block');
        group.querySelector('.set-reps').value='3';
        addSetToGroup(group,'Row');
        addSetToGroup(group,'Row',{weight_kg:null,reps:8},'draft');
        addSetToGroup(group,'Row',{weight_kg:null,reps:''});
    }""")
    assert page.locator('.previous-value').evaluate_all("els => els.map(b=>[b.dataset.weightKg,b.dataset.reps])") == [['50','8'],['50',''],['','8'],['','']]


GEOMETRY = r"""() => {
    const rect=n=>{const r=n.getBoundingClientRect();return {left:r.left,right:r.right,
        top:r.top,bottom:r.bottom,width:r.width,height:r.height}};
    const words=n=>{const w=[], walker=document.createTreeWalker(n,NodeFilter.SHOW_TEXT);
        while(walker.nextNode()) { const t=walker.currentNode;
            for(const m of t.textContent.matchAll(/\S+/g)) {
                const range=document.createRange();range.setStart(t,m.index);range.setEnd(t,m.index+m[0].length);
                w.push({text:m[0],...rect(range),fragments:range.getClientRects().length});
            }
        } return w;};
    return {viewport:innerWidth,documentWidth:document.documentElement.scrollWidth,
        bodyClass:document.body.className,
        panels:[...document.querySelectorAll('.tab-panel')].filter(n=>getComputedStyle(n).display!=='none').map(n=>n.id),
        startVisible:getComputedStyle(document.querySelector('#workout-start-panel')).display!=='none',
        rows:[...document.querySelectorAll('.set-row')].map(row=>({
            row:rect(row),track:getComputedStyle(row).gridTemplateColumns,
            controls:[...row.querySelectorAll('.set-index-pill,.previous-value,.set-weight,.set-reps,.done-set,.remove-set')].map(n=>({
                cls:n.className,...rect(n),font:getComputedStyle(n).fontSize,text:n.textContent,
                words:words(n),name:n.getAttribute('aria-label'),tabIndex:n.tabIndex,
                before:getComputedStyle(n,'::before').content})),
            caption:row.querySelector('.previous-source')?{
                ...rect(row.querySelector('.previous-source')),text:row.querySelector('.previous-source').textContent,
                font:getComputedStyle(row.querySelector('.previous-source')).fontSize,
                words:words(row.querySelector('.previous-source'))}:null
        }))};
}"""


@pytest.mark.parametrize('width,scale,theme,unit', [(w,s,t,u) for w,s in [(320,1),(320,2),(390,1),(430,1),(1024,1),(1440,1),(1440,2)] for t in ('light','dark') for u in ('kg','lb')])
def test_full_row_shipped_source_layout(browser, shell_server, width, scale, theme, unit):
    page, state = _page(browser, shell_server)
    requests, external = state['requests'], state['external']
    try:
        page.set_viewport_size({'width':width,'height':900 if width>320 else 844})
        _rows(page)
        page.emulate_media(color_scheme=theme)
        assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches") is (theme == 'dark')
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()") == ('#08080a' if theme == 'dark' else '#f5f5f7')
        page.evaluate('unit=>setWorkoutWeightUnit(unit)', unit)
        # Enlarge all text in the active workout surface, not just the button.
        # Freeze computed pixel sizes before changing any parent (no compounding).
        page.evaluate("""scale => {
            const nodes=[document.querySelector('#workouts-panel'),...document.querySelectorAll('#workouts-panel *')];
            const sizes=nodes.map(n=>parseFloat(getComputedStyle(n).fontSize));
            nodes.forEach((n,i)=>n.style.fontSize=`${sizes[i]*scale}px`);
        }""", scale)
        page.locator('.previous-source').evaluate_all("els=>els.forEach(n=>n.style.display='none')")
        # Compare incumbent control geometry without the approved narrow reflow.
        # This is a test-only baseline override, never a shipped layout adapter.
        legacy = page.add_style_tag(content='''@media (max-width: 360px) {
            #workouts-panel .set-row > :not(.previous-source) {
                grid-row: auto !important; grid-column: auto !important;
            }
            #workouts-panel .previous-value::before { content: none !important; }
        }''')
        baseline = page.evaluate(GEOMETRY)
        legacy.evaluate('n=>n.remove()')
        page.locator('.previous-source').evaluate_all("els=>els.forEach(n=>n.style.removeProperty('display'))")
        receipt = page.evaluate(GEOMETRY)
        receipt.update({'scale':scale,'browser':browser.version,'baseline':baseline,'shippedSemantics':True})
        errors=[]
        for i,(row,before) in enumerate(zip(receipt['rows'],baseline['rows'])):
            if row['track'] != before['track']: errors.append([i,'track changed'])
            for c,b in zip(row['controls'],before['controls']):
                # Only Previous may move/expand; every other control keeps its
                # incumbent horizontal placement, size and enlarged font.
                if c['cls'] != 'previous-value' or width > 360:
                    for prop in ['left','width','font','height']:
                        if c[prop] != b[prop]: errors.append([i,c['cls'],prop,'changed'])
                elif c['font'] != b['font']:
                    errors.append([i,'Previous font changed'])
                if (c['cls'] != 'previous-value' or width > 360) and c['height'] < b['height']:
                    errors.append([i,c['cls'],'height shrunk'])
                # Ledger slice 3: .remove-set is behind the exercise's "Edit
                # sets" toggle, so at rest it has no box at all; a 0x0 rect
                # is not "outside the row" and must not be scored as one.
                on_screen = bool(c['width']) and bool(c['height'])
                if c['cls'] == 'previous-value' and on_screen and c['height'] < 44:
                    errors.append([i,'Previous tap height below 44px'])
                if on_screen and (c['right']>row['row']['right']+.5 or c['left']<row['row']['left']-.5): errors.append([i,c['cls'],'outside row'])
                if c['cls']=='previous-value':
                    for word in c['words']:
                        if word['left']<c['left']-.5 or word['right']>c['right']+.5 or word['fragments'] != 1:
                            errors.append([i,'number clipped/fragmented',word])
            # Pairwise two-dimensional containment, including the reflowed button.
            for j,a in enumerate(row['controls']):
                for b in row['controls'][j+1:]:
                    if min(a['right'],b['right'])>max(a['left'],b['left'])+.5 and min(a['bottom'],b['bottom'])>max(a['top'],b['top'])+.5:
                        errors.append([i,'control overlap',a['cls'],b['cls']])
            cap=row['caption']
            assert cap['width'] == cap['height'] == 0
            removes = [c for c in row['controls'] if 'remove-set' in c['cls']]
            assert removes and all(not c['width'] and not c['height'] for c in removes), removes
            if width <= 360:
                previous = row['controls'][1]
                assert previous['before'] in ('none', 'normal')
                others = [c for c in row['controls']
                          if c['cls'] != 'previous-value' and c['width'] and c['height']]
                assert abs(previous['width']-row['row']['width']) <= .5
                assert previous['bottom'] <= min(c['top'] for c in others) + .5
            if i+1<len(receipt['rows']) and row['row']['bottom']>receipt['rows'][i+1]['row']['top']+.5:
                errors.append([i,'row overlap'])
        receipt['violations']=errors
        receipt['sourceHashes']={f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in ['app/static/app.js','app/static/styles.css','app/static/index.html','app/static/service-worker.js']}
        _save(page,f'shipped-{width}-{scale}x-{theme}-{unit}',receipt)
        assert receipt['documentWidth'] <= width, receipt
        assert not errors, json.dumps(errors,indent=2)
        for i, caption in enumerate(['Previous: from recorded history','Previous — Load: from recorded history · Reps: not specified','Previous — Load: not specified · Reps: from resumed draft','Previous: no values']):
            b=page.locator('.previous-value').nth(i)
            assert page.locator('#'+b.get_attribute('aria-describedby')).inner_text()==caption
            assert page.locator('.set-row').nth(i).locator(':scope > button, :scope > input:not(.hidden)').count()==5
            assert page.locator('.previous-source').nth(i).get_attribute('tabindex') is None
        assert page.locator('.previous-source').evaluate_all("els=>new Set(els.map(n=>n.id)).size===els.length && els.every(n=>n.tagName==='P' && n.parentElement.classList.contains('set-row'))")
        receipt['scrolledVisibility']=[]
        for i in range(4):
            row=page.locator('.set-row').nth(i)
            row.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
            visible=row.evaluate("""row => {
                const clear=n=>{const r=n.getBoundingClientRect();const x=(r.left+r.right)/2,y=(r.top+r.bottom)/2;
                    return y>=0 && y<innerHeight && n.contains(document.elementFromPoint(x,y));};
                // Ledger slice 3: .remove-set is behind the exercise's "Edit
                // sets" toggle and has no box at rest. Every control that is
                // on screen must still be genuinely hittable at its centre,
                // which is what this check is for.
                return {controls:[...row.querySelectorAll('.previous-value,.set-weight,.set-reps,.done-set')].map(clear),
                    hiddenRemove:[...row.querySelectorAll('.remove-set')].every(n=>n.getBoundingClientRect().height===0),
                    caption:row.querySelector('.previous-source').getBoundingClientRect().height > 0};
            }""")
            receipt['scrolledVisibility'].append(visible)
            assert all(visible['controls']) and visible['hiddenRemove'] and not visible['caption'], visible
            row.screenshot(path=str(OUT/f'shipped-{width}-{scale}x-{theme}-{unit}-row-{i+1}-scrolled.png'))
        # Native keyboard activation of the original existing numeric button.
        b=page.locator('.previous-value').first
        b.focus()
        b.press('Shift+Tab')
        page.keyboard.press('Tab')
        assert b.evaluate('el=>el===document.activeElement')
        receipt['focusStyle']=b.evaluate("el=>({visible:el.matches(':focus-visible'),outline:getComputedStyle(el).outline,boxShadow:getComputedStyle(el).boxShadow})")
        assert receipt['focusStyle']['visible']
        b.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
        page.screenshot(path=str(OUT/f'shipped-{width}-{scale}x-{theme}-{unit}-focus-viewport.png'))
        b.press('Enter')
        assert b.evaluate('el=>el===document.activeElement')
        b.press('Space')
        assert page.locator('.set-weight').first.input_value()==('50' if unit=='kg' else '110.2')
        assert page.locator('.set-reps').first.input_value()=='8'
        assert page.locator('.set-done').count()==0
        b.press('Tab')
        assert page.locator('.set-weight').first.evaluate('el=>el===document.activeElement')
        # emulate_media may reset Chromium's pointer emulation; honor the actual device capability.
        touch_keypad = width < 1024 and page.evaluate("matchMedia('(pointer: coarse)').matches")
        assert page.locator('#workout-keypad').is_visible() is touch_keypad
        page.keyboard.press('Shift+Tab')
        # Captions create no tab stop; the unchanged keypad can manage focus.
        assert not page.locator('.previous-source').evaluate_all('els=>els.includes(document.activeElement)')
        assert not external, external
        assert not [r for r in requests if r[0] not in ('GET','HEAD')], requests
        receipt['requests']=requests
        receipt['externalRequests']=external
        receipt['interaction']='Enter/Space reuse 50/8, focus retained, next Tab reaches load/keypad, no caption stop; no network mutations'
        (OUT/f'shipped-{width}-{scale}x-{theme}-{unit}.json').write_text(json.dumps(receipt,indent=2))
    finally:
        page.close()
