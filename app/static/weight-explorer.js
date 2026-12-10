/* Private measured-only weight explorer. No interpolation or estimated trend. */
(() => {
  'use strict';
  window.createWeightExplorer = ({ root, read, today, generation, active, nutrientView, detail, liftUnit }) => {
    let days = 90, epoch = 0, controller = null, resize = null;
    let metric = 'weight', weights = null, history = null, weightError = false, historyError = false;
    // S52: Strength is one lift's estimated 1RM per session, read from
    // /api/exercises/history (the server's one Epley helper -- nothing is
    // estimated here). Cached per lift until the explorer is cleared.
    let lifts = new Map(), liftChoice = '';
    const liftSelect = root.querySelector('#weight-explorer-lift');
    const liftField = liftSelect?.closest?.('.trends-lift') || null;
    const liftUnits = () => {
      const unit = typeof liftUnit === 'function' ? liftUnit() : null;
      return unit && typeof unit.fromKg === 'function' ? unit : { label: 'kg', fromKg: kg => kg };
    };
    const friendly = date => new Date(`${date}T12:00:00`).toLocaleDateString('en-GB', {day:'numeric',month:'short', ...(date.slice(0,4) !== today().slice(0,4) ? {year:'numeric'} : {})});
    const unitFor = () => metric === 'weight' ? 'kg' : metric === 'training' ? 'sets' : metric === 'strength' ? liftUnits().label : 'g';
    const summary = root.querySelector('#weight-explorer-summary');
    const plot = root.querySelector('#weight-explorer-plot');
    const selection = root.querySelector('#weight-explorer-selection');
    const list = root.querySelector('#weight-explorer-list');
    const retry = root.querySelector('#weight-explorer-retry');
    const rangeText = root.querySelector('#weight-explorer-window');
    // S40: the value head above the chart -- the latest recorded value in the
    // h2 size with a quiet unit. Optional, so an older shell still renders.
    const valueHead = root.querySelector('#weight-explorer-value');
    const setValue = row => {
      if (!valueHead) return;
      if (!row) { valueHead.textContent = ''; return; }
      const number = document.createElement('strong'), unit = document.createElement('span');
      number.className = 'num';
      number.textContent = metric === 'weight' || metric === 'strength' ? row.weight_kg.toFixed(1) : String(Math.round(row.weight_kg * 10) / 10);
      unit.className = 'unit'; unit.textContent = unitFor();
      valueHead.replaceChildren(number, unit);
    };
    const count = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
    const ymd = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
    function clear() {
      epoch += 1;
      controller?.abort();
      controller = null;
      resize?.disconnect(); resize = null;
      plot.replaceChildren(); list.replaceChildren();
      summary.textContent = ''; selection.textContent = ''; rangeText.textContent = '';
      if (valueHead) valueHead.textContent = '';
      retry.hidden = true;
      root.dataset.state = 'idle';
      weights = null; history = null; weightError = false; historyError = false;
      lifts = new Map();
      liftSelect?.replaceChildren?.();
    }
    // The lifts with load in the returned window, most-trained first: sessions,
    // then sets, then name. The picker defaults to the first.
    function loadedLifts(data) {
      const byKey = new Map();
      for (const workout of data?.workouts || []) {
        const seen = new Set();
        for (const set of workout.sets || []) {
          const name = String(set.exercise || '').trim();
          if (!name || !(set.weight_kg > 0) || !(set.reps > 0)) continue;
          const key = name.toLowerCase();
          const lift = byKey.get(key) || { name, sessions: 0, sets: 0, latest: '' };
          if (!seen.has(key)) { seen.add(key); lift.sessions += 1; }
          lift.sets += 1;
          if (workout.date >= lift.latest) { lift.latest = workout.date; lift.name = name; }
          byKey.set(key, lift);
        }
      }
      return [...byKey.values()].sort((a, b) => b.sessions - a.sessions || b.sets - a.sets || a.name.localeCompare(b.name));
    }
    function syncLiftPicker(options, chosen) {
      if (!liftSelect || typeof liftSelect.append !== 'function') return;
      const names = options.map(lift => lift.name);
      const current = [...(liftSelect.options || [])].map(option => option.value);
      if (current.join('\n') !== names.join('\n')) {
        liftSelect.replaceChildren(...names.map(name => {
          const option = document.createElement('option');
          option.value = name; option.textContent = name;
          return option;
        }));
      }
      liftSelect.value = chosen;
    }
    async function loadLift(name) {
      const key = name.toLowerCase();
      if (lifts.has(key)) return;
      const token = { pending: true };
      lifts.set(key, token);
      const request = epoch, auth = generation();
      let result;
      try {
        const data = await read(`/api/exercises/history?exercise=${encodeURIComponent(name)}&limit=200`);
        result = { sessions: Array.isArray(data?.sessions) ? data.sessions : [] };
      } catch {
        result = { error: true };
      }
      if (lifts.get(key) !== token) return;
      if (request !== epoch || auth !== generation()) {
        // Superseded by a reload: forget it, and let a still-open Strength view ask again.
        lifts.delete(key);
        if (metric === 'strength' && history && auth === generation() && active()) show();
        return;
      }
      lifts.set(key, result);
      if (metric === 'strength' && active()) show();
    }
    function showStrength(data) {
      const start = data.start_date, end = data.end_date;
      rangeText.textContent = `${friendly(start)} – ${friendly(end)}`;
      const options = loadedLifts(data);
      if (liftField) liftField.hidden = !options.length;
      if (!options.length) {
        root.dataset.state = 'empty';
        summary.textContent = 'No lifts with load recorded in this period.';
        return;
      }
      const lift = options.find(item => item.name.toLowerCase() === liftChoice.toLowerCase()) || options[0];
      syncLiftPicker(options, lift.name);
      const cached = lifts.get(lift.name.toLowerCase());
      if (!cached || cached.pending) {
        root.dataset.state = 'loading';
        summary.textContent = 'Loading estimated 1RM…';
        loadLift(lift.name);
        return;
      }
      if (cached.error) {
        root.dataset.state = 'error';
        summary.textContent = 'Strength history unavailable. Please retry.';
        return;
      }
      const { label, fromKg } = liftUnits();
      const rows = cached.sessions
        .filter(item => item.e1rm_kg != null && item.date >= start && item.date <= end)
        .map(item => ({
          date: item.date, id: item.workout_id, title: item.title,
          weight_kg: Number(fromKg(item.e1rm_kg)),
          extra: item.best_set ? `best set ${Number(fromKg(item.best_set.weight_kg))} ${label} × ${item.best_set.reps}` : '',
        }))
        .filter(row => Number.isFinite(row.weight_kg))
        .sort((a, b) => a.date.localeCompare(b.date) || a.id - b.id);
      if (rows.length < 2) {
        root.dataset.state = 'empty';
        summary.textContent = rows.length
          ? `One session of ${lift.name} in this period. Log it again to see a trend.`
          : `No sessions of ${lift.name} with load in this period.`;
        return;
      }
      render(rows, start, end);
      rangeText.textContent += ` · ${count(rows.length, 'session')}`;
    }
    function show() {
      resize?.disconnect(); resize = null;
      plot.replaceChildren(); list.replaceChildren(); selection.replaceChildren();
      if (valueHead) valueHead.textContent = '';
      root.dataset.metric = metric;
      root.querySelector('#weight-explorer-heading').textContent = metric === 'weight' ? 'Recorded weigh-ins' : metric === 'training' ? 'Recorded sets' : metric === 'strength' ? 'Estimated 1RM' : 'Recorded protein';
      if (liftField) liftField.hidden = metric !== 'strength';
      root.querySelector('#body-entry-shortcut').hidden = metric !== 'weight';
      retry.hidden = metric !== 'weight' || !weightError;
      const data = metric === 'weight' ? weights : history;
      if (!data) {
        const failed = metric === 'weight' ? weightError : historyError;
        root.dataset.state = failed ? 'error' : 'loading';
        summary.textContent = failed ? 'Recorded values unavailable. Please retry.' : 'Loading recorded values…';
        return;
      }
      if (metric === 'strength') { showStrength(data); return; }
      const start = data.start || data.start_date, end = data.end || data.end_date;
      const rows = metric === 'weight' ? data.measurements : metric === 'training'
        ? data.workouts.map(r => ({...r, weight_kg:r.set_count}))
        : data.nutrition_days.map(r => ({...r, weight_kg:nutrientView(r,'protein_g').value}));
      rangeText.textContent = `${friendly(start)} – ${friendly(end)}`;
      render(rows.filter(r => typeof r.weight_kg === 'number' && Number.isFinite(r.weight_kg)), start, end);
      // S40: the count moved off the sentence beside the value and onto the
      // window line, so "Down 0.2 kg since 17 Aug" stays one plain sentence.
      const plotted = rows.filter(r => typeof r.weight_kg === 'number' && Number.isFinite(r.weight_kg)).length;
      if (metric === 'weight' && plotted) rangeText.textContent += ` · ${count(plotted, 'weigh-in')}`;
      if (metric === 'nutrition') {
        for (const row of rows.filter(r => typeof r.weight_kg !== 'number')) {
          const li = document.createElement('li'); li.className = 'list-row';
          li.textContent = `${friendly(row.date)} · Protein not fully recorded`; list.append(li);
        }
      }
    }
    function render(rows, start, end) {
      if (!rows.length) {
        root.dataset.state = 'empty';
        summary.textContent = metric === 'weight' ? 'Not enough weigh-ins in this period yet.' : metric === 'training' ? 'No recorded sessions in this period.' : 'No complete protein values in this period.';
        return;
      }
      const first = rows[0], last = rows[rows.length-1];
      const change = last.weight_kg - first.weight_kg;
      summary.textContent = metric === 'weight'
        ? rows.length < 2 ? 'Not enough weigh-ins in this period yet.' : change === 0 ? `Unchanged since ${friendly(first.date)}` : `${change < 0 ? 'Down' : 'Up'} ${Math.abs(Number(change.toFixed(2)))} kg since ${friendly(first.date)}`
        : metric === 'training' ? `${rows.length} recorded session${rows.length === 1 ? '' : 's'} in the last ${days} days.`
        : metric === 'strength' ? change === 0 ? `Unchanged since ${friendly(first.date)}` : `${change < 0 ? 'Down' : 'Up'} ${Math.abs(Number(change.toFixed(1)))} ${unitFor()} since ${friendly(first.date)}`
        : `Protein recorded on ${rows.length} day${rows.length === 1 ? '' : 's'} in this period; logged food may not cover a full day.`;
      root.dataset.state = 'ready';
      setValue(last);
      const ns = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(ns, 'svg');
      svg.classList.add('weight-measured-plot');
      svg.setAttribute('role', 'group'); svg.setAttribute('aria-label', 'Recorded values. Focus a point and press Enter or Space to inspect.');
      const values = rows.map(r => r.weight_kg);
      const lo = Math.min(...values), hi = Math.max(...values);
      // S40 (design spec 1.8): the domain is the data padded by 12 % and
      // snapped outward to a "nice" step (1, 2 or 5 x 10^n) that draws 3-6
      // horizontal hairlines. Body weight is fitted to the weigh-ins it draws
      // (S29: a fixed wide window flattened three months of movement into a
      // sixth of the plot); counts and protein keep their zero baseline --
      // quantities, where a truncated axis would misstate the ratio between
      // days.
      // S52: a lift's estimated 1RM is fitted the same way -- its movement is
      // the point, and a zero baseline would flatten it to a line.
      const fitted = metric === 'weight' || metric === 'strength';
      const pad = fitted ? Math.max((hi-lo)*0.12, 0.2) : Math.max(hi*0.12, 1);
      const low = fitted ? lo-pad : 0, high = hi+pad;
      const snap = v => Math.round(v*1000)/1000;
      let step = 1, min = 0, max = 1;
      for (let power = -1; power < 6; power += 1) {
        const found = [1,2,5].map(n => n*10**power).find(candidate => {
          const a = fitted ? snap(Math.floor(low/candidate+1e-9)*candidate) : 0;
          const b = snap(Math.ceil(high/candidate-1e-9)*candidate);
          if (Math.round((b-a)/candidate)+1 > 6) return false;
          step = snap(candidate); min = a; max = b; return true;
        });
        if (found) break;
      }
      while (Math.round((max-min)/step)+1 < 3) {
        if (fitted && min-step >= 0) min = snap(min-step); else max = snap(max+step);
      }
      min = Math.max(0, min);
      const time = d => Date.parse(`${d}T12:00:00Z`);
      const begin = time(start), span = Math.max(86400000, time(end)-begin);
      function node(tag, attrs, text, parent = svg) {
        const n = document.createElementNS(ns, tag);
        Object.entries(attrs).forEach(([k,v]) => n.setAttribute(k, v));
        if (text != null) n.textContent = text;
        parent.append(n); return n;
      }
      // Hairlines with their labels on the right, outside the plot.
      const ticks = Array.from({length:Math.round((max-min)/step)+1}, (_, i) => snap(min+step*i)).map(v => ({v,
        line: node('line', {class:'weight-grid'}),
        label: node('text', {'text-anchor':'start', 'dominant-baseline':'middle'}, fitted ? v.toFixed(1) : `${Number(v.toFixed(1))}`)
      }));
      // X labels: first, middle and last day of the window; the last is the
      // latest and reads in ink.
      const dates = document.createElement('div');
      dates.className = 'weight-date-labels';
      dates.setAttribute('aria-hidden', 'true');
      const middle = new Date(begin + Math.round(span/2/86400000)*86400000).toISOString().slice(0,10);
      for (const date of [start, middle, end]) {
        const label = document.createElement('span');
        label.textContent = friendly(date);
        if (date === end) label.className = 'is-latest';
        dates.append(label);
      }
      // The selected point's vertical hairline. One series, straight segments
      // between recorded points: no smoothing, no area, no gradient.
      const rule = node('line', {class:'weight-selection-rule', 'aria-hidden':'true', visibility:'hidden'});
      const connecting = node('polyline', {class:'weight-measured-line', 'aria-hidden':'true'});
      // Points: small --ink-4 dots at 1M, none at 3M and longer; the latest
      // weigh-in and the selected one are the 5px ink dot with a surface
      // ring -- the pair the owner actually reads a point for. The radii are
      // attributes rather than CSS geometry properties because those are not
      // safe on every iOS Safari the phone may be running.
      // A sparse window keeps its dots: with a dozen weigh-ins or fewer the
      // line alone would not show where the readings are.
      const dense = days >= 90 && rows.length > 12;
      svg.classList.toggle('is-dense', dense);
      let plotTop = 0, plotBottom = 0, plotRight = 0, chip = null, selectedPoint = null;
      function applyMarkerRadii() {
        for (const {marker} of points) {
          const r = marker.classList.contains('selected') || marker.classList.contains('is-latest') ? 5 : 1;
          marker.setAttribute('rx', r); marker.setAttribute('ry', r);
        }
      }
      const valueText = row => `${fitted ? row.weight_kg.toFixed(1) : row.weight_kg} ${unitFor()}`;
      // The value chip above the selected point (below it when the point is
      // too close to the top), kept inside the plot so it never covers a
      // Y label. Built on first selection, so an unselected chart carries no
      // empty text node.
      function placeSelection() {
        if (!selectedPoint) return;
        if (!chip) {
          chip = node('g', {class:'weight-selection-chip', 'aria-hidden':'true'});
          node('rect', {rx:6, ry:6}, null, chip);
          node('text', {'text-anchor':'middle', 'dominant-baseline':'central'}, '', chip);
        }
        const [box, label] = chip.children;
        const x = +selectedPoint.c.getAttribute('cx'), y = +selectedPoint.c.getAttribute('cy');
        Object.entries({x1:x, x2:x, y1:plotTop, y2:plotBottom}).forEach(([k,v]) => rule.setAttribute(k, v));
        rule.setAttribute('visibility', 'visible');
        label.textContent = valueText(selectedPoint.row);
        const size = label.getBBox(), w = Math.ceil(size.width)+16, h = Math.ceil(size.height)+6;
        const left = Math.max(0, Math.min(x-w/2, plotRight-w));
        let top = y-12-h;
        if (top < 0) top = Math.min(y+12, plotBottom-h);
        Object.entries({x:left, y:top, width:w, height:h}).forEach(([k,v]) => box.setAttribute(k, v));
        label.setAttribute('x', left+w/2); label.setAttribute('y', top+h/2);
      }
      function inspect(row, circle) {
        selection.textContent = `${friendly(row.date)} · ${row.weight_kg} ${unitFor()}${row.extra ? ` · ${row.extra}` : ''}${row.title ? ` · ${row.title}` : ''}`;
        if (metric === 'weight') detail?.(row, selection);
        points.forEach(p => {
          const selected = p.c === circle;
          p.c.classList.toggle('selected', selected);
          p.marker.classList.toggle('selected', selected);
          p.c.setAttribute('aria-pressed', String(selected));
          if (selected) selectedPoint = p;
        });
        applyMarkerRadii();
        placeSelection();
      }
      const points = rows.map(row => {
        const c = node('circle', {
          r:22, class:'weight-point-hit', tabindex:0, role:'button', 'aria-pressed':'false', 'aria-label':`${friendly(row.date)}: ${row.weight_kg} ${unitFor()}`});
        const marker = node('ellipse', {class:'weight-point-marker', rx:1, ry:1, 'aria-hidden':'true'});
        c.addEventListener('click', e => { if (e.detail === 0) inspect(row,c); });
        c.addEventListener('pointerup', e => {
          // Keyboard/programmatic activation addresses this row. Native pointer
          // input resolves overlapping hit areas by distance to visible centers.
          // Pointer coordinates retain subpixels; MouseEvent click rounds them,
          // which can choose the neighboring record in a dense or scaled chart.
          let nearest = null, distance = Infinity;
          for (const point of points) {
            const matrix = point.c.getScreenCTM();
            if (!matrix) continue;
            const center = new DOMPoint(point.c.cx.baseVal.value, point.c.cy.baseVal.value).matrixTransform(matrix);
            const squared = (center.x-e.clientX)**2 + (center.y-e.clientY)**2;
            // Exact coincident centers cannot identify a unique row by pointer;
            // keep a stable first-row tie, with keyboard/list access to every row.
            if (squared < distance) { nearest = point; distance = squared; }
          }
          if (nearest) inspect(nearest.row,nearest.c);
        });
        c.addEventListener('keydown', e => { if (['Enter',' '].includes(e.key)) { e.preventDefault(); inspect(row,c); } });
        const li = document.createElement('li'), b = document.createElement('button');
        b.type = 'button'; b.className = 'secondary list-row';
        const dateLabel = document.createElement('span'), valueLabel = document.createElement('strong');
        dateLabel.textContent = friendly(row.date); valueLabel.textContent = `${row.weight_kg} ${unitFor()}`;
        b.append(dateLabel, valueLabel);
        const chevron = document.createElementNS(ns, 'svg'), path = document.createElementNS(ns, 'path');
        chevron.setAttribute('viewBox','0 0 16 16'); chevron.setAttribute('aria-hidden','true'); chevron.classList.add('list-chevron');
        path.setAttribute('d','m6 3 5 5-5 5'); path.setAttribute('fill','none'); path.setAttribute('stroke','currentColor');
        chevron.append(path); b.append(chevron);
        b.addEventListener('click', () => { inspect(row,c); selection.scrollIntoView({block:'nearest'}); }); li.append(b); list.prepend(li);
        return {row, c, marker};
      });
      plot.append(svg, dates);
      // Native CSS-pixel coordinates: no fixed viewBox scales down text on
      // phones. The height is the stylesheet's (200px phone, 280px desktop);
      // relayout existing nodes so resize/text enlargement preserves
      // focus/selection.
      function layout() {
        const bounds = svg.getBoundingClientRect();
        const width = bounds.width, height = bounds.height;
        if (!width || !height) return;
        const font = parseFloat(getComputedStyle(ticks[0].label).fontSize);
        const gutter = Math.max(...ticks.map(t => t.label.getBBox().width)) + 12;
        const left = 8, right = width - gutter, edge = Math.max(8, Math.ceil(font*0.6));
        plotTop = edge; plotBottom = height - edge; plotRight = right;
        const yAt = v => plotBottom - (v-min)/(max-min)*(plotBottom-plotTop);
        for (const tick of ticks) {
          const y = yAt(tick.v);
          Object.entries({x1:0,x2:right,y1:y,y2:y}).forEach(([k,v]) => tick.line.setAttribute(k,v));
          tick.label.setAttribute('x',right+10); tick.label.setAttribute('y',y);
        }
        dates.style.setProperty('--plot-gutter', `${gutter}px`);
        const vertices = [];
        // Quarter-pixel coordinates. An SVG attribute is stored as a float32,
        // so an arbitrary fraction makes `cx - r` and `cx + r` round apart and
        // a 44px hit circle measure 43.99999 -- which is a touch target below
        // its floor as far as any check is concerned. Quarters are exact in
        // float32, so the target is the size it says it is.
        const q = value => Math.round(value*4)/4;
        for (const {row,c,marker} of points) {
          const x = q(left+(time(row.date)-begin)/span*(right-left));
          const y = q(yAt(row.weight_kg));
          for (const point of [c, marker]) {
            point.setAttribute('cx', x); point.setAttribute('cy', y);
          }
          vertices.push(`${x},${y}`);
        }
        connecting.setAttribute('points', vertices.join(' '));
        const lastMarker = points.length ? points[points.length - 1].marker : null;
        points.forEach(({marker}) => marker.classList.toggle('is-latest', marker === lastMarker));
        applyMarkerRadii();
        placeSelection();
      }
      layout();
      resize = new ResizeObserver(layout); resize.observe(svg);
      ticks.forEach(t => resize.observe(t.label));
      selection.textContent = 'Select a point or a history row for details.';
    }
    async function load() {
      const savedHistory = history, savedLifts = lifts;
      clear(); history = savedHistory; lifts = savedLifts;
      if (!active()) return;
      const request = epoch, auth = generation();
      controller = new AbortController();
      const end = today(), d = new Date(`${end}T12:00:00`);
      d.setDate(d.getDate() - days + 1);
      const start = ymd(d);
      rangeText.textContent = `${friendly(start)} – ${friendly(end)}`;
      root.dataset.state = 'loading'; summary.textContent = 'Loading measured weights…';
      const owns = () => request === epoch && auth === generation() && active();
      try {
        const data = await read(`/api/weights?start=${start}&end=${end}`, { signal: controller.signal });
        if (!owns()) return;
        if (!data.complete || data.start !== start || data.end !== end) throw new Error('Incomplete weight window.');
        weights = data; show();
      } catch (err) {
        if (!owns()) return;
        root.dataset.state = 'error';
        summary.textContent = `Weights unavailable. ${err.message || 'Please retry.'}`;
        retry.hidden = false;
        weightError = true; show();
      }
    }
    root.querySelectorAll('[data-weight-days]').forEach(b => b.addEventListener('click', () => {
      days = Number(b.dataset.weightDays);
      root.querySelectorAll('[data-weight-days]').forEach(v => v.setAttribute('aria-pressed', String(v === b)));
      history = null; load();
    }));
    retry.addEventListener('click', load);
    liftSelect?.addEventListener?.('change', () => { liftChoice = liftSelect.value || ''; show(); });
    root.querySelectorAll('[data-trends-metric]').forEach(b => b.addEventListener('click', () => {
      metric = b.dataset.trendsMetric;
      root.querySelectorAll('[data-trends-metric]').forEach(v => v.setAttribute('aria-pressed', String(v === b)));
      show();
    }));
    return { load, clear, setHistory(data, failed = false) { history = data; historyError = failed; if (metric !== 'weight' && (data || failed)) show(); } };
  };
})();
