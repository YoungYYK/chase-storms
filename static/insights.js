const insights = (() => {
    const $ = id => document.getElementById(id);
    const fmt = (n, digits = 1) => Number.isFinite(n) ? n.toFixed(digits) : '—';
    async function get(url, options) {
        const response = await fetch(url, options);
        if (!response.ok) throw new Error('请求失败，请稍后重试');
        return response.json();
    }

    function render(data) {
        const m = data.indicators || {}, risk = data.risk;
        const names = {pressure:'气压变化', humidity:'湿度上升', cooling:'降温',
            spread:'露点差缩小', external:'外部高湿', radar:'回波接近'};
        const factors = risk && Object.keys(names).filter(k => risk.factors[k]).map(k => names[k]);
        const cards = [
            ['降雨前兆 · ' + (risk ? risk.level : '数据不足'), risk ? risk.score : '—', '分',
                risk ? factors.join(' · ') || '未触发评分条件' : '需要当前及一小时前的完整分钟'],
            ['露点温度', fmt(m.dew), '°C', '露点差 ' + fmt(m.spread) + ' °C'],
            ['体感温度 · 无风估算', fmt(m.apparent), '°C', '气温变化 ' + fmt(data.temperature_rate,2) + ' °C/h'],
            ['水汽压差 VPD', fmt(m.vpd,2), 'kPa', '按最近一次本地观测计算']
        ];
        $('insights').innerHTML = cards.map(([title,value,unit,sub]) =>
            '<div class="card"><div class="card-title">' + title + '</div><div class="card-value">' +
            value + '<small>' + unit + '</small></div><div class="card-sub">' + sub + '</div></div>').join('');
    }

    let frames = [], timer, point, selected;
    const img = $('radarImg'), slider = $('timeline'), marker = $('radarMarker');
    function mark() {
        marker.hidden = !$('showPoint').checked || !point || img.naturalWidth !== 924 || img.naturalHeight !== 734;
        if (!marker.hidden) {
            marker.style.left = img.offsetLeft + point[0]*img.width/924 + 'px';
            marker.style.top = img.offsetTop + point[1]*img.height/734 + 'px';
        }
    }
    img.onload = () => {
        img.style.display = 'block';
        $('radarPlaceholder').style.display = 'none';
        mark();
    };
    img.onerror = () => {
        img.style.display = 'none';
        marker.hidden = true;
        $('radarPlaceholder').style.display = 'block';
        $('radarPlaceholder').textContent = '雷达图暂不可用';
    };
    $('showPoint').onchange = mark;
    new ResizeObserver(mark).observe(img);
    function show(i) {
        slider.value = i;
        const frame = frames[i];
        selected = frame?.id;
        $('radarTime').textContent = frame ? frame.time + ' · ' + (i+1) + '/' + frames.length : '缓存图 · 等待新产品';
        const url = frame ? '/radar_image?frame=' + frame.id : '/radar_image';
        if (img.getAttribute('src') !== url || !img.naturalWidth) img.src = url;
    }
    function pause() {
        clearInterval(timer);
        timer = null;
        $('play').textContent = '播放';
    }
    $('play').onclick = () => {
        if (timer) return pause();
        $('play').textContent = '暂停';
        timer = setInterval(() => show((Number(slider.value)+1)%frames.length), 750);
    };
    slider.oninput = () => { pause(); show(Number(slider.value)); };
    $('latestFrame').onclick = () => { pause(); show(Math.max(0,frames.length-1)); };
    function updateRadar(info) {
        const live = !timer && (!selected || selected === frames[frames.length-1]?.id);
        frames = info.frames;
        point = info.point;
        slider.max = Math.max(0, frames.length-1);
        slider.disabled = $('play').disabled = frames.length < 2;
        if (slider.disabled) pause();
        const pos = frames.findIndex(f => f.id === selected);
        show(live || pos < 0 ? Number(slider.max) : pos);
    }
    $('radarRefreshBtn').onclick = async function () {
        this.disabled = true;
        $('radarTime').textContent = '正在更新…';
        try {
            const data = await get('/radar_refresh', {method:'POST'});
            updateRadar(data);
            $('latestFrame').click();
        } catch { $('radarTime').textContent = '更新失败，保留缓存'; }
        finally { this.disabled = false; }
    };

    function refresh() {
        get('/radar_info').then(updateRadar).catch(() => { $('radarTime').textContent = '雷达信息获取失败'; });
        get('/operations').then(data => {
            const jobs = Object.entries(data.tasks).map(([k,v]) => k + '：' + v.status + ' ' + v.time);
            const errors = data.rejected.map(v => v.reason + ' ' + v.count + ' 次，最近 ' + v.time);
            $('operations').textContent = jobs.concat(errors.length ? errors : ['未发现异常上报']).join('　·　');
        }).catch(() => { $('operations').textContent = '状态获取失败'; });
    }

    let history = [], chart, report;
    function events(list) {
        if (JSON.stringify(list) === JSON.stringify(history)) return;
        history = list;
        report = null;
        $('testTable').replaceChildren();
        $('testText').textContent = '模拟门槛不影响实际推送。按分钟回放，匹配随后 60 分钟内的人工事件。';
        for (const id of ['reviewA','reviewB']) {
            const select = $(id), before = select.value;
            select.replaceChildren();
            if (id === 'reviewB') select.add(new Option('不对比',''));
            for (const e of list) select.add(new Option(e.start_time || e.event_id, e.event_id));
            if (list.some(e => e.event_id === before)) select.value = before;
        }
        $('reviewBtn').disabled = !list.length;
        chart?.clear();
        $('reviewChart').classList.remove('visible');
        $('reviewTable').replaceChildren();
        $('reviewText').textContent = '选择一至两场暴雨，以开始时间为零点对齐雨前 6 小时观测。';
    }
    function table(id, labels, rows) {
        const el = document.createElement('table');
        [labels,...rows].forEach((row,i) => {
            const tr = el.insertRow();
            row.forEach(v => {
                const cell = document.createElement(i ? 'td' : 'th');
                cell.textContent = v;
                tr.append(cell);
            });
        });
        $(id).replaceChildren(el);
    }

    async function review() {
        const ids = [...new Set([$('reviewA').value, $('reviewB').value].filter(Boolean))];
        if (!ids.length) return;
        $('reviewBtn').disabled = true;
        try {
            const rows = await Promise.all(ids.map(id => get('/rain_review?id=' + encodeURIComponent(id))));
            if (rows.some(r => !r || !Object.keys(r.samples).length)) throw new Error('缺少事件起点或分钟汇总，首次启动请稍后再试。');
            const metric = [1,0,2][$('reviewMetric').selectedIndex];
            const axis = Array.from({length:360},(_,i) => i-360);
            $('reviewChart').classList.add('visible');
            if (!chart) chart = echarts.init($('reviewChart'));
            chart.resize();
            chart.setOption({
                tooltip:{trigger:'axis'}, legend:{textStyle:{color:'#8495ab'}},
                grid:{left:55,right:24,top:48,bottom:45},
                xAxis:{type:'category',data:axis,axisLabel:{formatter:'{value} 分'}},
                yAxis:{type:'value',scale:true},
                series:rows.map(r => ({name:r.start,type:'line',showSymbol:false,
                    data:axis.map(k => r.samples[k] ? Number(r.samples[k][metric].toFixed(2)) : null)}))
            },true);
            $('reviewText').textContent = '横轴为距开始的分钟数；变化是各时段首尾分钟均值之差，峰值按 10 分钟变化折算。断线表示缺测。';
            table('reviewTable',['事件','雨前','温差 °C','气压差 hPa','湿度差 (百分点)','最大气压变速 hPa/h','最大降温 °C/h','提前量 (分)'],
                rows.flatMap((r,i) => r.windows.map(w => [
                    r.start,w.hours+' h',...[0,1,2].map(j => fmt(w.delta?.[j],2)),fmt(w.pressure),fmt(w.cooling),
                    !report ? '请回测' : !(ids[i] in report.model.leads) ? '缺测' : report.model.leads[ids[i]] ?? '未命中'
                ])));
        } catch (e) {
            chart?.clear();
            $('reviewChart').classList.remove('visible');
            $('reviewTable').replaceChildren();
            $('reviewText').textContent = e.message;
        } finally { $('reviewBtn').disabled = false; }
    }
    window.addEventListener('resize', () => chart?.resize());
    $('reviewBtn').onclick = review;
    $('reviewMetric').onchange = review;
    $('threshold').oninput = e => { $('thresholdLabel').textContent = e.target.value; };
    const percent = (n,d) => d ? (100*n/d).toFixed(1)+'%' : '—';
    $('testBtn').onclick = async function () {
        this.disabled = true;
        $('testText').textContent = '正在按分钟回放…';
        try {
            report = await get('/backtest?threshold=' + $('threshold').value);
            if (!report) throw new Error('暂无有开始时间的事件');
            const {baseline,model,total,threshold,start,end,radar_minutes} = report;
            $('testText').textContent = start.slice(0,10)+' 至 '+end.slice(0,10)+' · '+total+' 场中 '+model.eligible+
                ' 场可评估（雨前 60 分钟至少 30 个有效点）。雷达覆盖 '+radar_minutes+
                ' 分钟。未匹配不等于误报，可能有漏记。模拟不改变推送设置。';
            table('testTable',['规则','预警数','命中','命中率','漏报','漏报率','未匹配','未匹配占比'],
                [baseline,model].map((r,i) => [i ? '评分 ≥ '+threshold : '旧条件（同口径）',r.alerts,
                    r.hits,percent(r.hits,r.eligible),r.missed,percent(r.missed,r.eligible),
                    r.unmatched,percent(r.unmatched,r.alerts)]));
            await review();
        } catch (e) {
            $('testTable').replaceChildren();
            $('testText').textContent = e.message;
        } finally { this.disabled = false; }
    };
    return {render, events, refresh};
})();
