/* Shared by the dashboard tiles and the detail table. Revalidate old JSON on read. */
window.FreeTools = (() => {
  const names = {stock:'證交所行情', nav:'預估淨值', dividend:'除息預告', bond:'櫃買發行資料'};
  const reasons = {
    timeout:'讀取逾時', fetch_error:'抓取失敗', invalid_response:'回應異常', empty:'來源空白',
    invalid_date:'日期缺漏或無效', mixed_dates:'多個資料日期', future_date:'未來日期',
    non_trading_date:'行情日期為休市日', invalid_codes:'代號缺漏或重複', invalid_close:'收盤價缺漏',
    invalid_bond:'發行欄位不全', no_candidates:'無有效候選資料', unchanged_stale:'沿用原批次', count_drop:'筆數異常減少', regression:'資料日期倒退',
    same_day_partial:'保留同日原資料', unconfirmed_close:'尚未收盤', no_matches:'未匹配到淨值'
  };
  const local = d => new Date(d.getTime()+8*3600e3).toISOString();
  const stamp = s => s && Number.isFinite(Date.parse(s)) ? local(new Date(s)).slice(0,16).replace('T',' ') : '無紀錄';

  function iso(value) {
    const m = /^(\d{3,4})([-/]?)(\d{2})\2(\d{2})$/.exec(String(value).trim());
    if (!m) return null;
    const date = (Number(m[1])+(m[1].length===3?1911:0))+'-'+m[3]+'-'+m[4];
    const d = new Date(date+'T00:00:00Z');
    return Number.isFinite(d.getTime()) && d.toISOString().slice(0,10)===date ? date : null;
  }
  function openDay(day,c) {
    const closed = c?.closed_weekdays?.[day.slice(0,4)];
    if (!Array.isArray(closed) || !closed.length || !Array.isArray(c.extra_closed) ||
        !Array.isArray(c.extra_open) || closed.some(x=>!iso(day.slice(0,4)+x))) return null;
    if (c.extra_closed.includes(day)) return false;
    if (c.extra_open.includes(day)) return true;
    const w = new Date(day+'T00:00:00Z').getUTCDay();
    return w!==0 && w!==6 && !closed.includes(day.slice(5).replace('-',''));
  }
  function market(now,c) {
    const t = local(now), today = t.slice(0,10), open = openDay(today,c);
    if (open==null || !/^([01]\d|2[0-3]):[0-5]\d$/.test(c.cutoff))
      return {today,phase:'日曆待確認'};
    if (open && t.slice(11,16)>=c.cutoff) return {today,phase:'盤後',expected:today};
    const phase = open?'尚未收盤':'休市';
    for(let i=1;i<=31;i++) {
      const expected = new Date(Date.parse(today)-i*864e5).toISOString().slice(0,10);
      const active = openDay(expected,c);
      if (active===null) break;
      if (active) return {today,phase,expected};
    }
    return {today,phase};
  }
  function issue(s) {
    return reasons[s?.reason] || (/timeout|timed out/i.test(s?.error||'')?'讀取逾時':'抓取失敗');
  }
  function inspect(j,cb,c,now=new Date()) {
    if (!Array.isArray(j?.rows) || j.rows.some(r=>!r||typeof r!=='object')) throw Error('資料格式異常');
    const {today,phase,expected} = market(now,c);
    const dates = new Set(j.rows.map(r=>iso(cb?r.Date:r.date)));
    const day = dates.size===1 ? [...dates][0] : null;
    const source = j.sources?.[cb?'bond':'stock'];
    const invalid = !day || day>today || (!cb && openDay(day,c)===false) ||
                    (j.schema_version===2 && j.data_date!==day);
    const problems = [];
    if (!j.rows.length) problems.push('尚無可用資料');
    else if (invalid) problems.push(dates.size>1?'資料日期不一致':'資料日期異常');
    else if (!expected) problems.push('交易日待確認');
    else if (day<expected) problems.push(cb?'發行資料落後':'行情落後');
    else if (phase==='休市') problems.push('休市 · 最近交易日資料');
    else if (phase==='尚未收盤') problems.push(day===today?'尚未收盤 · 待核對':'尚未收盤 · 前一交易日資料');

    const failed = source?.ok===false || j.status==='fallback' || j.status==='unavailable';
    if (failed) {
      const why = reasons[j.reason] || issue(source);
      problems.push((cb?'櫃買':'行情')+why+(j.rows.length?'，沿用舊資料':''));
    } else if (j.retained_previous) problems.push(reasons[j.reason]||'沿用舊資料');
    const aux = cb?[]:[...new Set([...(j.failed_optional||[]),...(j.missing_sources||[]),
      ...['nav','dividend'].filter(k=>j.sources?.[k]?.ok===false)])];
    if (aux.length || j.partial) problems.push('部分失敗'+(aux.length?'（'+aux.map(k=>names[k]||k).join('、')+'）':''));
    const verified = !invalid && expected===day && phase==='盤後' && j.fresh===true &&
                     j.schema_version===2 && j.status==='current' && j.expected_date===day &&
                     source?.ok===true && stamp(j.attempted_at).slice(0,10)===today &&
                     stamp(j.generated_at).slice(0,10)===today &&
                     (cb || ['nav','dividend'].every(k=>j.sources?.[k]?.ok===true));
    if (!problems.length && !verified) problems.push('更新狀態待核對');
    return {day,phase,expected,today,invalid,
      ok:verified && !problems.length,
      level:failed||invalid?'bad':problems.length?'warn':'ok',
      label:problems.join(' · ') || '資料日期符合本交易日',
      dateText:day || (dates.size>1?'混合日期':'未確認')};
  }
  async function get(url) {
    const controller = new AbortController();
    const timer = setTimeout(()=>controller.abort(),12000);
    try {
      const response = await fetch(url,{cache:'no-store',signal:controller.signal});
      if (!response.ok) throw Error('HTTP '+response.status);
      return await response.json();
    } catch(e) {
      if (e.name==='AbortError') throw Error('讀取逾時');
      throw e;
    } finally { clearTimeout(timer); }
  }
  let calendar;
  async function read(prefix,cb) {
    const [j,c] = await Promise.all([get(prefix+(cb?'cb':'etf')+'.json'),
      calendar ||= get(prefix+'calendar.json').catch(()=>{calendar=null;return null;})]);
    return {j,c,info:inspect(j,cb,c)};
  }
  function tiles() {
    for (const key of ['etf','cb']) {
      const node = document.getElementById('tool-'+key);
      if (!node || node.dataset.loading) continue;
      node.dataset.loading='1';
      node.className='muted';
      node.textContent='核對資料日期中…';
      read('free-tools/',key==='cb').then(({j,info})=>{
        node.className='muted '+info.level;
        node.textContent=info.label+'\n'+(key==='cb'?'發行資料 ':'行情 ')+info.dateText+
          '\n嘗試 '+stamp(j.attempted_at);
      }).catch(()=>{node.className='muted bad';node.textContent='讀取失敗 · 日期未確認';})
        .finally(()=>{delete node.dataset.loading;});
    }
  }
  return {names,reasons,iso,stamp,inspect,read,tiles,issue};
})();
