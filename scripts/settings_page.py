# -*- coding: utf-8 -*-
"""settings_page.py —— BotCabin 旧版设置页(仪表盘版, /legacy 排障用)。

设计原则(2026-10-31 定稿):
  首屏 = 状态灯 + 当前待办(体检驱动,做完即消,);
  一键检测/一键修复;分项详情默认收起;高级项折叠。
本文件只含 HTML/CSS/JS;数据端点在 configure_token.py:
  GET  /api/selfcheck   体检(含摘要)
  POST /api/repair      {item: key} 逐项修复(仅本地文件/配置类)
GET  /api/status      桥/配对状态
POST /api/pair        配对码核销
"""

HTML = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BotCabin · 旧版设置</title>
<style>
:root{--ok:#16a34a;--bad:#dc2626;--warn:#d97706;--opt:#64748b;--line:#e5e7eb;--bg:#f8fafc}
*{box-sizing:border-box}
body{font-family:"Microsoft YaHei",system-ui,sans-serif;margin:0;background:var(--bg);color:#111827}
.wrap{max-width:860px;margin:0 auto;padding:14px}
h1{font-size:20px;margin:8px 0 2px}
.sub{color:#6b7280;font-size:12px;margin-bottom:10px}
.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}
.card h2{font-size:14px;margin:0 0 8px}
.lights{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}
.light{border:1px solid var(--line);border-radius:8px;padding:6px 10px;font-size:12px;background:#fff;display:flex;align-items:center;gap:6px}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block}
.dot.g{background:var(--ok)} .dot.r{background:var(--bad)} .dot.y{background:var(--warn)} .dot.gy{background:#cbd5e1}
button{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:8px 14px;font-size:13px;cursor:pointer}
button.ghost{background:#fff;color:#2563eb;border:1px solid #93c5fd}
button:disabled{opacity:.5}
.todo{border-left:4px solid var(--warn);background:#fffbeb;border-radius:8px;padding:10px 12px;margin:8px 0}
.todo.done{border-left-color:var(--ok);background:#f0fdf4}
.todo b{font-size:14px}
.todo .how{color:#374151;font-size:13px;margin-top:4px}
.todo .btns{margin-top:8px}
.item{border-top:1px dashed var(--line);padding:8px 2px;font-size:13px}
.item .st{font-weight:bold}
.item .st.ok{color:var(--ok)} .item .st.bad{color:var(--bad)} .item .st.opt{color:var(--opt)}
input[type=text]{width:100%;padding:8px;border:1px solid #d1d5db;border-radius:8px;font-size:13px}
label{font-size:12px;color:#374151}
.msg{font-size:12px;margin-left:8px}
.msg.ok{color:var(--ok)} .msg.bad{color:var(--bad)} .msg.wait{color:var(--warn)}
details{margin-top:8px} summary{cursor:pointer;font-size:13px;color:#2563eb}
.wbmock{background:#1f2937;border-radius:10px;padding:10px;margin:8px 0;font-size:12px;color:#e5e7eb}
.wbmock .bar{background:#374151;border-radius:6px;padding:4px 8px;display:flex;gap:8px}
.wbmock .row{display:flex;justify-content:space-between;align-items:center;background:#111827;
  border:1px solid #4b5563;border-radius:6px;padding:6px 8px;margin:6px 0}
.wbmock .row.hl{border:2px solid #f59e0b}
.wbmock .btn{background:#f59e0b;color:#111827;border-radius:6px;padding:3px 10px;font-weight:bold}
.arrow{color:#f59e0b;font-weight:bold}
.step{display:flex;gap:8px;margin:6px 0;font-size:13px}
.step .n{background:#2563eb;color:#fff;border-radius:50%;min-width:20px;height:20px;
  display:flex;align-items:center;justify-content:center;font-size:12px}
.hide{display:none}
.foot{color:#9ca3af;font-size:11px;margin:14px 0;text-align:center}
.notice{background:#ecfdf5;border:1px solid #a7f3d0;border-radius:8px;padding:8px 12px;font-size:13px;margin:8px 0}
.rowline{display:flex;gap:8px;align-items:center;margin:6px 0}
.cst{font-size:12px;margin-left:6px}
.cst.ok{color:var(--ok);font-weight:bold}
.cst.bad{color:var(--bad);font-weight:bold}
.cst.wait{color:var(--warn)}
.cst.none{color:#9ca3af}
#clist li{margin:6px 0;list-style:decimal}
#clist li.cur{color:#2563eb;font-weight:bold}
</style></head>
<body><div class="wrap">
<div class="notice" style="background:#fff7ed;border-color:#fdba74">💡 本页由你电脑上的「BotCabin 控制台服务」驱动。若打不开或 404 →
双击桌面<b>「启动 BotCabin 守护」</b>,再刷新本页。</div>
<h1>BotCabin</h1>
<div class="sub">语音 → WorkBuddy 干活 → 语音播报 ｜ <span id="ver">v0.8</span> <span id="notice"></span></div>

<div class="card">
  <div class="lights" id="lights">加载中…</div>
  <div class="rowline">
    <button id="scan">🔄 一键检测</button>
    <button id="fixall" class="ghost">🛠 一键修复</button>
    <span id="smsg" class="msg"></span>
  </div>
  <div id="summary" style="font-size:13px;margin-top:6px"></div>
</div>

<div class="card" id="startcard">
  <h2>🚀 启动语音入口</h2>
  <div style="font-size:13px;color:#374151">守护是连接小智设备的本地服务;启动后语音任务即可送达 WorkBuddy。</div>
  <div class="rowline" style="margin-top:10px">
    <button id="startbtn" style="font-size:16px;padding:10px 22px;font-weight:bold">▶ 启动语音入口</button>
    <label style="font-size:13px;display:flex;align-items:center;gap:4px">
      <input type="checkbox" id="autostart_cb"> 开机自动启动
    </label>
    <span id="startmsg" class="msg"></span>
  </div>
</div>

<div class="card">
  <h2>📋 当前待办</h2>
  <div id="todos">检测后自动生成:该做的步骤会出现在这里,做完一件消一件。</div>
  <details id="itemsdetail" style="display:none;margin-top:8px">
    <summary>分项明细</summary>
    <div id="items"></div>
  </details>
</div>


<div class="card" id="obsui">
  <h2>📊 用量与会话(近 7 天)</h2>
  <div class="rowline">
    <button id="obsrefresh" class="ghost">刷新</button>
    <span id="obsmsg" class="msg"></span>
    <span id="obscloud" style="font-size:12px;margin-left:auto"></span>
  </div>
  <div id="obssum" style="margin-top:8px">加载中…</div>
  <div style="font-size:12px;color:#6b7280;margin-top:8px">最近会话(点开看完整问答;原文只存在本机)</div>
  <div id="obssessions" style="margin-top:4px"></div>
</div>

<div class="card" id="plugincard">
  <h2>🧩 执行体导入(插排式)</h2>
  <div style="font-size:13px;color:#374151">把别的 AI 应用(IDE/助手/聊天工具)接进小智语音入口:
  <b>一键扫描</b>系统里的 AI 应用,勾选后批量导入;也可以导入 manifest 文件。</div>
  <div class="rowline" style="margin-top:8px">
    <button id="pscan">🔍 一键扫描系统 AI 应用</button>
    <input type="text" id="pextra" placeholder="扫不到?手动填 exe 路径(选填)"
           style="flex:1;min-width:160px;font-size:12px">
    <span id="pmsg" class="msg"></span>
  </div>
  <div id="pscanarea"></div>
  <div class="rowline" style="margin-top:8px">
    <input type="file" id="pfile" accept=".json,application/json"
           style="font-size:12px;border:1px solid #d1d5db;border-radius:8px;padding:6px">
    <button id="pimport">导入文件</button>
    <span id="pmsg2" class="msg"></span>
  </div>
  <details style="margin-top:6px">
    <summary>没有文件?粘贴 manifest 内容导入</summary>
    <textarea id="pjson" rows="8" placeholder='粘贴 plugin.json 内容…'
      style="width:100%;margin-top:6px;font-size:12px;font-family:Consolas,monospace;
             border:1px solid #d1d5db;border-radius:8px;padding:8px"></textarea>
    <div class="rowline"><button id="pimport2">校验并导入</button></div>
  </details>
  <div style="font-size:12px;color:#6b7280;margin-top:8px">
    傻瓜式接入:命令行跑 <b>python scripts/import_agent.py</b>(自动探测端口/输入框/模型面板,生成 manifest)。
  </div>
  <div id="plist" style="margin-top:8px">已装插件加载中…</div>
</div>

<details class="card">
  <summary><b>高级:配对码 / 接入点 / 商店上报</b></summary>
  <div style="margin-top:8px">
    <label>6 位配对码(对小智说「配对」可获得)</label>
    <input type="text" id="pc" placeholder="如 843210" maxlength="6" inputmode="numeric" autocomplete="off">
    <div class="rowline"><button id="pair">配对并连接</button><span id="pmsg"></span></div>

    <label>接入点地址(wss://… 或纯 token;一般不需要动)</label>
    <input type="text" id="ep" placeholder="wss://api.xiaozhi.me/mcp/?token=…" autocomplete="off">
    <div class="rowline"><button id="save">保存并测试</button><span id="msg"></span></div>

    <label>商店服务器地址</label>
    <input type="text" id="ss" placeholder="https://商店域名" autocomplete="off">
    <label>商店令牌</label>
    <input type="text" id="st" placeholder="留空保持不变" autocomplete="off">
  </div>
</details>

<div class="card" id="calibcard">
  <h2>🎙 ④ 让小智语音更懂你(可选,约 1 分钟)</h2>
  <div id="cmain">
    <div style="font-size:13px;color:#374151">
      请把设备拿到电脑旁边,对设备念以下 5 句 —— 系统会自动生成你的专属热词表,
      之后人名/歌名/自定义说法的识别准确率明显提升。识别偏差也不用担心,那正是最有价值的热词来源。
    </div>
    <ol id="clist">
      <li id="cli0">帮我算一下十三乘以二十四等于多少 <span class="cst none" id="cs0">待念</span></li>
      <li id="cli1">把明天早上七点的闹钟打开 <span class="cst none" id="cs1">待念</span></li>
      <li id="cli2">我想听一首周杰伦的歌 <span class="cst none" id="cs2">待念</span></li>
      <li id="cli3">我要用 WorkBuddy 写一首诗 <span class="cst none" id="cs3">待念</span></li>
      <li id="cli4">你的自定义词句(选填):念给设备听,再在框里打出正确写法
        <input type="text" id="cw" placeholder="正确写法,如:把空调调到26度" autocomplete="off" style="width:60%">
        <span class="cst none" id="cs4">选填</span></li>
    </ol>
    <div id="chint" style="font-size:12px;color:#6b7280;margin:4px 0">点「开始校准」后逐句引导,每句念完自动判定。</div>
    <div class="rowline">
      <button id="cstart">开始校准</button>
      <button class="ghost" id="cskip">跳过,以后再说</button>
      <span id="cmsg" class="msg"></span>
    </div>
    <div class="rowline" id="cbad" style="display:none">
      <span id="cheard" style="font-size:12px;color:#b45309;flex:1"></span>
      <button class="ghost" id="cretry" style="padding:4px 10px;font-size:12px">重念这句</button>
      <button class="ghost" id="cnext" style="padding:4px 10px;font-size:12px">就这样,下一句</button>
    </div>
    <details id="cdetail" style="display:none;margin-top:6px"><summary>校准明细</summary><div id="cdetailbody" style="font-size:12px;color:#374151"></div></details>
  </div>
  <div id="cdone" style="display:none">
    <div style="font-size:13px;color:#111827" id="cdonetext"></div>
    <div class="rowline" style="margin-top:6px"><button class="ghost" id="credo">重新校准</button></div>
  </div>
</div>

<div class="foot">守护与设置页已加入登录自启;电脑重启后自动运行。</div>
</div>

<script>
const $ = s => document.querySelector(s);
const esc = t => (t||"").replace(/</g,"&lt;");
function setMsg(sel, t, cls){ const m=$(sel); m.textContent=t; m.className=cls||""; }
// 本机来源守卫:所有写请求带此头(服务端校验,防外部网页跨站调用本端口)
function postJSON(url, body){
  return fetch(url, { method:'POST', headers:{'Content-Type':'application/json',
                                              'X-Requested-With':'xiaozhi-local'},
                      body: JSON.stringify(body || {}) }).then(r => r.json());
}

async function scan(){
  setMsg('#smsg','检测中…','msg wait');
  try{
    const j = await (await fetch('/api/selfcheck')).json();
    render(j);
  }catch(e){ setMsg('#smsg','检测失败:'+e,'msg bad'); }
}

function lights(items){
  const m = {}; items.forEach(i=>m[i.key]=i);
  const def = [["tunnel","桥"],["daemon","守护"],["pair","配对"],["autostart","自启"]];
  return def.map(([k,n])=>{
    const i = m[k]; if(!i) return "";
    const cls = i.ok ? "g" : (i.sev==="opt" ? "y" : "r");
    return `<span class="light"><span class="dot ${cls}"></span>${n}</span>`;
  }).join("");
}

function todos(items){
  const m = {}; items.forEach(i=>m[i.key]=i);
  const t = [];
  if(m.daemon && !m.daemon.ok)
    t.push(["双击桌面「启动 BotCabin 守护」","在你的电脑桌面上找到它,双击一次即可(之后开机自动运行)。",
            `<button class="ghost" onclick="repair('daemon')">我双击了,帮我确认</button>`]);
  if(m.autostart && !m.autostart.ok)
    t.push(["开机自启未设置","勾选本卡下方的「开机自动启动」即可(写 HKCU Run 键,可随时取消)。",
            `<button class="ghost" onclick="document.getElementById('autostart_cb').scrollIntoView({block:'center'})">去勾选</button>`]);
  if(m.desktop_entry && !m.desktop_entry.ok)
    t.push(["创建桌面启动入口(自动)","点一下即可修复,文件会创建到你真正的桌面上。",
            `<button onclick="repair('desktop_entry')">一键修复</button>`]);
  if(m.pair && !m.pair.ok)
    t.push(["完成配对","对小智说「配对」拿 6 位码,填到下方高级区,或按 WB 指引操作。",
            `<button class="ghost" onclick="document.getElementById('pc').scrollIntoView()">去填码</button>`]);
  if(!t.length)
    return '<div class="todo done"><b>✅ 一切正常,没有待办。</b><div class="how">直接对小智说话即可使用。</div></div>';
  return t.map(([title,how,btn],i)=>
    `<div class="todo"><b>${i+1}. ${title}</b><div class="how">${how}</div><div class="btns">${btn}</div></div>`).join("");
}

function render(j){
  const items = j.items;
  $("#lights").innerHTML = lights(items);
  $("#todos").innerHTML = todos(items);
  const coreN = items.filter(i=>i.sev==="core").length;
  $("#summary").innerHTML = `核心项 ${j.summary.passed}/${coreN} 通过` + (j.summary.all_ok ? " 🎉" : "");
  $("#items").innerHTML = items.map(i=>{
    const st = i.ok ? '<span class="st ok">✓ 正常</span>'
      : (i.sev==="opt" ? '<span class="st opt">○ 可选</span>' : '<span class="st bad">✗ 未就绪</span>');
    const btn = (!i.ok && i.fixable) ? `<button onclick="repair('${i.key}')">修复</button>` : "";
    return `<div class="item"><b>${esc(i.name)}</b> ${st}<br><span style="color:#6b7280">${esc(i.detail)}</span> ${btn}</div>`;
  }).join("");
  setMsg('#smsg', `检测完成 ${new Date().toLocaleTimeString()}`, 'msg ok');
}

async function repair(item){
  try{
    const j = await postJSON('/api/repair', {item});
    alert(j.detail || (j.ok ? "完成" : "失败"));
  }catch(e){ alert('请求失败:'+e); }
  scan();
}
$("#fixall").onclick = async () => {
  try{
    const j = await (await fetch('/api/selfcheck')).json();
    for(const it of j.items.filter(i=>!i.ok && i.fixable)){
      await postJSON('/api/repair', {item:it.key});
    }
  }catch(e){}
  scan();
};
$("#scan").onclick = scan;

$('#startbtn').onclick = async () => {
  $('#startbtn').disabled = true;
  $('#startmsg').textContent = '正在启动…'; $('#startmsg').className = 'msg wait';
  try {
    const j = await postJSON('/api/start', {});
    $('#startmsg').textContent = j.ok ? '✅ ' + (j.message || '已启动') : '⚠ ' + (j.message || '启动失败');
    $('#startmsg').className = j.ok ? 'msg ok' : 'msg bad';
    if (j.ok) setTimeout(scan, 4000);
  } catch (e) {
    $('#startmsg').textContent = '请求失败:' + e; $('#startmsg').className = 'msg bad';
  }
  $('#startbtn').disabled = false;
};
$('#autostart_cb').onchange = async () => {
  const on = $('#autostart_cb').checked;
  $('#autostart_cb').disabled = true;
  try {
    const j = await postJSON('/api/autostart', { enabled: on });
    $('#startmsg').textContent = (j.ok ? '✅ ' : '⚠ ') + (j.message || '');
    $('#startmsg').className = j.ok ? 'msg ok' : 'msg bad';
    if (!j.ok) $('#autostart_cb').checked = !on;
  } catch (e) {
    $('#startmsg').textContent = '请求失败:' + e; $('#startmsg').className = 'msg bad';
    $('#autostart_cb').checked = !on;
  }
  $('#autostart_cb').disabled = false;
};

async function loadStatus(){
  try{
    const j = await (await fetch('/api/status')).json();
    if(j.has_config) $('#ep').value = j.endpoint || '';
    if(j.store_server) $('#ss').value = j.store_server;
    if(j.has_store_token) $('#st').placeholder = '已保存(留空保持不变)';
    if(j.notice) $('#notice').textContent = '📢 ' + j.notice;
    const c = j.device_caps || {};
    const bits = [];
    bits.push(c.has_screen ? '有屏' + (c.screen ? '(' + c.screen + ')' : '') : '无屏');
    bits.push(c.has_keys ? '有按键' : '无按键');
    $('#devcaps').textContent = (c.label || '小智设备') + ' · ' + bits.join(' / ')
      + ' · 已随心跳同步服务端(适配列表)';
    // 任务确认区
    const ct = j.confirm_tasks || [];
    $('#confirmcard').style.display = ct.length ? '' : 'none';
    $('#confirmlist').innerHTML = ct.map(t =>
      `<div class="item"><b>#${esc(t.id.slice(0,6))}</b> ${esc(t.text)}`
      + ` <span style="color:#6b7280">(${esc(t.source)})</span> `
      + `<button onclick="confirmTask('${esc(t.id)}',true)">✅ 确认执行</button> `
      + `<button class="ghost" onclick="confirmTask('${esc(t.id)}',false)">✖ 拒绝</button></div>`
    ).join("") || '';
  }catch(e){}
}
async function confirmTask(id, ok){
  try{
    await postJSON('/api/tasks/confirm', { id, ok });
  }catch(e){}
  loadStatus(); scan();
}
$('#pair').onclick = async () => {  const code = $('#pc').value.trim();
  if(!/^\\d{6}$/.test(code)) return setP('请填 6 位数字配对码','bad');
  $('#pair').disabled=true; setP('正在核销…','msg wait');
  try{
    const j = await postJSON('/api/pair', {code});
    setP(j.ok ? '✅ 配对成功!已连上你的小智。' : '❌ '+(j.message||'失败'), j.ok?'ok':'bad');
    if(j.ok) scan();
  }catch(e){ setP('请求失败:'+e,'bad'); }
  $('#pair').disabled=false;
};
function setP(t,cls){const m=$('#pmsg');m.textContent=t;m.className=cls||"";}
$('#save').onclick = async () => {
  const body = { endpoint: $('#ep').value.trim(), store_server: $('#ss').value.trim() };
  const st = $('#st').value.trim(); if(st) body.store_token = st;
  if(!body.endpoint && !body.store_server && !st) return setMsg('#msg','没有要保存的内容','bad');
  setMsg('#msg','保存中…','msg wait');
  try{
    const j = await postJSON('/api/save', body);
    setMsg('#msg', j.ok ? '✅ '+j.message : '❌ '+j.message, j.ok?'ok':'bad');
  }catch(e){ setMsg('#msg','请求失败:'+e,'bad'); }
};
/* ===== ④ 首次校准「让小智语音更懂你」 ===== */
const CALIB_SPOKEN = ["帮我算一下十三乘以二十四等于多少", "把明天早上七点的闹钟打开",
                      "我想听一首周杰伦的歌", "我要用 WorkBuddy 写一首诗"];
const CALIB_MOCK_HEARD = ["帮我算一下13乘以24等于多少", "把明天早上7点的闹钟打开",
                          "我要用work body写一首诗", ""];
let calibMock = true;           // 无管理令牌时用演示数据走交互;令牌保存后自动切真实链路
let cItems = [], cIdx = 0, cSince = 0, cResolve = null;
function setC(i, t, cls) { const e = document.getElementById("cs" + i); if (e) { e.textContent = t; e.className = "cst " + (cls || "none"); } }
function cMark(i) { for (let k = 0; k < 5; k++) document.getElementById("cli" + k).classList.toggle("cur", k === i); }
function cSetHint(t) { document.getElementById("chint").textContent = t; }
function cShowChoice(heard) {
  document.getElementById("cheard").textContent = heard ? ('刚才听成了:「' + heard + '」—— 偏差词正是最有价值的热词') : '没等到设备识别文本';
  document.getElementById("cbad").style.display = '';
}
function cHideChoice() { document.getElementById("cbad").style.display = 'none'; }
function cMsg(t, cls) { const m = document.getElementById("cmsg"); m.textContent = t; m.className = 'msg ' + (cls || ''); }
function csim(a, b) {
  a = (a || "").replace(/\\s/g, ""); b = (b || "").replace(/\\s/g, "");
  if (!a || !b) return 0;
  const m = a.length, n = b.length, dp = [];
  for (let i = 0; i <= m; i++) dp.push(new Array(n + 1).fill(0));
  for (let i = 1; i <= m; i++) for (let j = 1; j <= n; j++)
    dp[i][j] = a[i - 1] === b[j - 1] ? dp[i - 1][j - 1] + 1 : Math.max(dp[i - 1][j], dp[i][j - 1]);
  return dp[m][n] / a.length;
}
async function calibLast(since) {
  if (calibMock) { await new Promise(r => setTimeout(r, 700)); return { ok: true, text: CALIB_MOCK_HEARD[cIdx] || "" }; }
  try { return await (await fetch('/api/calib/last?since=' + since)).json(); }
  catch (e) { return { ok: false, text: "" }; }
}
async function calibSubmit(items, skipped) {
  if (calibMock) return { ok: true, hotwords_added: Math.max(1, items.length * 2) };
  try { return await postJSON('/api/calib/submit', { items, skipped }); }
  catch (e) { return { ok: false, message: String(e) }; }
}
async function saveCalibToken() {
  const t = document.getElementById("ctoken").value.trim();
  if (!t) return true;   // 已有令牌/演示模式
  try {
    const j = await postJSON('/api/calib/token', { token: t });
    if (j.ok) { calibMock = false; return true; }
    cMsg('令牌被拒:' + (j.message || ''), 'bad'); return false;
  } catch (e) { cMsg('令牌保存失败:' + e, 'bad'); return false; }
}
function pollSentence() {
  return new Promise(resolve => {
    cSince = Math.floor(Date.now() / 1000);
    let waited = 0;
    const t = setInterval(async () => {
      waited += 2;
      const j = await calibLast(cSince);
      const text = ((j && j.text) || "").trim();
      if (text) { clearInterval(t); resolve(text); }
      else if (waited >= 90) { clearInterval(t); resolve(""); }
    }, 2000);
  });
}
async function runSentence(i) {
  const custom = i === 4;
  const spoken = custom ? document.getElementById("cw").value.trim() : CALIB_SPOKEN[i];
  if (custom && !spoken) { setC(4, '未填写', 'bad'); cSetHint('请先在框里打出正确写法,再念给设备听'); return 'retry'; }
  cMark(i); setC(i, '念…', 'wait'); cHideChoice();
  cSetHint('请对设备念第 ' + (i + 1) + ' 句' + (custom ? '(你的自定义词句)' : ''));
  const heard = await pollSentence();
  cItems.push({ spoken: spoken, heard: heard });
  if (!heard) { setC(i, '超时', 'bad'); cShowChoice(""); return 'choice'; }
  const s = csim(spoken, heard);
  if (!custom && s >= 0.8) { setC(i, '✓', 'ok'); cSetHint('识别准确 ✓'); return 'ok'; }
  setC(i, '✗', 'bad'); cShowChoice(heard); cSetHint('按「就这样」采集偏差热词,或重念');
  return 'choice';
}
function waitChoice() { return new Promise(resolve => { cResolve = resolve; }); }
function choicePick(v) { if (cResolve) { const r = cResolve; cResolve = null; r(v); } }
document.getElementById("cretry").onclick = () => choicePick('retry');
document.getElementById("cnext").onclick = () => choicePick('next');
document.getElementById("cstart").onclick = async () => {
  const b = document.getElementById("cstart");
  b.disabled = true; document.getElementById("cskip").disabled = true;
  if (!await saveCalibToken()) { b.disabled = false; document.getElementById("cskip").disabled = false; return; }
  cItems = []; cHideChoice(); cSetHint('校准开始…');
  try {
    for (let i = 0; i < 5; i++) {
      cIdx = i;
      let act;
      while (true) {
        act = await runSentence(i);
        if (act === 'ok' || act === 'next') break;
        if (act === 'retry') continue;
        await waitChoice();
        if (window.__cact === 'retry') continue;
        break;
      }
    }
    const j = await calibSubmit(cItems, false);
    const n = (j && j.hotwords_added) || 0;
    cFinish('done', '✅ 校准完成:热词表已更新(' + n + ' 个词)· ' + new Date().toLocaleDateString());
  } catch (e) { cMsg('校准中断:' + e, 'bad'); }
  b.disabled = false; document.getElementById("cskip").disabled = false;
};
document.getElementById("cskip").onclick = async () => {
  document.getElementById("cstart").disabled = true; document.getElementById("cskip").disabled = true;
  await calibSubmit(cItems, true);
  cFinish('skipped', '已跳过校准。以后想校准随时点「重新校准」。');
};
function cFinish(status, text) {
  document.getElementById("cdonetext").textContent = text;
  document.getElementById("cmain").style.display = 'none';
  const dt = document.getElementById("cdetailbody");
  dt.textContent = cItems.length ? cItems.map((it, i) => ((i + 1) + '. 念:' + it.spoken + ' / 听:' + (it.heard || '(未收到)'))).join('\\n') : '(未采集)';
  document.getElementById("cdetail").style.display = '';
  document.getElementById("calibcard").querySelector('h2').textContent = '🎙 ④ 让小智语音更懂你 · ' + (status === 'done' ? '已校准(' + new Date().toLocaleDateString() + ')' : '已跳过');
  document.getElementById("credo").onclick = () => {
    document.getElementById("cdone").style.display = 'none';
    document.getElementById("cmain").style.display = '';
    document.getElementById("calibcard").querySelector('h2').textContent = '🎙 ④ 让小智语音更懂你(可选,约 1 分钟)';
    document.getElementById("cstart").disabled = false; document.getElementById("cskip").disabled = false;
  };
}
async function loadCalib() {
  try {
    const j = await (await fetch('/api/calib/state')).json();
    calibMock = !j.has_admin_token;
    const tk = document.getElementById("ctoken");
    if (tk) tk.placeholder = j.has_admin_token ? '已保存(留空保持不变)' : '演示模式:无需令牌,数据为模拟;粘贴管理令牌走真实链路';
    if (j.status === 'done') cFinish('done', '✅ 已校准(' + (j.date || '') + ')' + (j.hotwords ? ' · 热词表 ' + j.hotwords + ' 个词' : ''));
    else if (j.status === 'skipped') cFinish('skipped', '已跳过校准。以后想校准随时点「重新校准」。');
  } catch (e) { /* 从未校准:保持初始待提示 */ }
}
loadCalib();
loadStatus(); scan();

// ===== 执行体导入(插排式) =====
async function loadPlugins(){
  try{
    const j = await (await fetch('/api/plugins')).json();
    const list = j.plugins || [];
    if(!list.length){ document.getElementById('plist').innerHTML =
      '<div style="font-size:12px;color:#9ca3af">还没有插件。用上方「导入文件」或向导命令接入第一个执行体。</div>'; return; }
    document.getElementById('plist').innerHTML = list.map(p =>
      `<div class="rowline" style="border-top:1px dashed #e5e7eb;padding:6px 0">
         <span class="dot ${p.enabled?'g':'gy'}"></span>
         <b style="font-size:13px">${esc(p.name)}</b>
         <span style="font-size:12px;color:#6b7280;flex:1">${esc(p.description||'')}</span>
         <button class="ghost" style="padding:4px 10px;font-size:12px"
           onclick="togglePlugin('${p.name}',${p.enabled?'false':'true'})">${p.enabled?'停用':'启用'}</button>
       </div>`).join("");
  }catch(e){ document.getElementById('plist').textContent = '插件列表读取失败:'+e; }
}
async function togglePlugin(name, enabled){
  const j = await postJSON('/api/plugins/toggle', {name, enabled});
  setMsg('#pmsg', j.message || (j.ok?'已'+(enabled?'启用':'停用'):'操作失败'), j.ok?'msg ok':'msg bad');
  loadPlugins();
}
async function importManifestText(text, msgSel){
  msgSel = msgSel || '#pmsg';
  if(!text.trim()){ setMsg(msgSel,'内容为空','msg bad'); return; }
  setMsg(msgSel,'校验中…','msg wait');
  const j = await postJSON('/api/plugins/import', {manifest: text});
  setMsg(msgSel, j.message || '', j.ok?'msg ok':'msg bad');
  if(j.ok){ document.getElementById('pjson').value=''; document.getElementById('pfile').value=''; }
  loadPlugins();
}
document.getElementById('pimport').onclick = async () => {
  const f = document.getElementById('pfile').files[0];
  if(!f){ setMsg('#pmsg2','先选一个 .plugin.json 文件','msg bad'); return; }
  const text = await f.text();
  importManifestText(text, '#pmsg2');
};
document.getElementById('pimport2').onclick = () => importManifestText(document.getElementById('pjson').value, '#pmsg2');

// ===== 用量与会话 =====
async function loadObs(){
  try{
    const st = await (await fetch('/api/status')).json();
    const oc = document.getElementById('obscloud');
    if(st.dashboard_url){
      oc.innerHTML = `☁ <a href="${st.dashboard_url}" target="_blank">云端看板(ID 尾号 ${esc(st.token_tail||'')})</a>`;
    } else {
      oc.textContent = '☁ 云端看板:完成配对后可用';
    }
    const u = await (await fetch('/api/usage?days=7')).json();
    const rows = (u.agents||[]).map(a=>{
      const models = Object.entries(a.models||{}).map(([m,n])=>`${m}×${n}`).join('、');
      return `<tr>
        <td><b>${esc(a.agent)}</b></td>
        <td>${a.tasks}</td>
        <td>${a.ok}/${a.fail}</td>
        <td>${Math.round((a.ok_rate||0)*100)}%</td>
        <td>${a.avg_seconds}s</td>
        <td>${a.free||0} 免费</td>
        <td>${a.credit_sum? a.credit_sum.toFixed(2):'0'}</td>
        <td style="font-size:11px;color:#6b7280">${esc(models)}</td>
      </tr>`;
    }).join("");
    document.getElementById('obssum').innerHTML = rows
      ? `<table style="width:100%;border-collapse:collapse;font-size:12px">
          <tr style="color:#6b7280;text-align:left"><th>执行体</th><th>单量</th><th>成/败</th><th>成功率</th><th>均耗时</th><th>免费</th><th>消耗</th><th>模型分布</th></tr>${rows}</table>`
      : '<div style="font-size:12px;color:#9ca3af">近 7 天还没有经桥投递的任务。</div>';
    const s = await (await fetch('/api/sessions?limit=15')).json();
    const list = (s.sessions||[]);
    document.getElementById('obssessions').innerHTML = list.length ? list.map(r=>{
      const tm = new Date((r.ts||0)*1000).toLocaleString();
      const badge = r.ok ? '<span style="color:#16a34a">✓</span>' : '<span style="color:#dc2626">✗</span>';
      const cost = r.usage ? (r.usage.free===true ? '<span style="color:#16a34a">免费</span>'
                  : (r.usage.kind==='credit' ? `消耗 ${r.usage.amount}` : '')) : '';
      return `<details style="border-top:1px dashed #e5e7eb;padding:4px 0">
        <summary style="font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
          ${badge} <b>${esc(r.agent||'?')}</b> ${cost} <span style="color:#9ca3af">${tm} · ${r.seconds||0}s · ${esc(r.model||'')}</span><br>
          <span style="color:#374151">${esc((r.prompt||'').slice(0,60))}</span></summary>
        <div style="font-size:12px;margin:6px 0">
          <b>问:</b> ${esc((r.prompt||'').slice(0,400))}<br>
          <b>答:</b> ${esc((r.reply||'').slice(0,600))}</div>
      </details>`;
    }).join("") : '<div style="font-size:12px;color:#9ca3af">还没有会话记录。</div>';
    setMsg('#obsmsg','', '');
  }catch(e){ setMsg('#obsmsg','读取失败:'+e,'msg bad'); }
}
document.getElementById('obsrefresh').onclick = loadObs;
loadObs();

// ===== 一键扫描 + 批量导入 =====
let scanCandidates = [];
document.getElementById('pscan').onclick = async () => {
  setMsg('#pmsg','扫描中…','msg wait');
  const area = document.getElementById('pscanarea');
  area.innerHTML = '<div style="font-size:12px;color:#6b7280">正在扫系统…</div>';
  try{
    const extra = document.getElementById('pextra').value.trim();
    const j = await postJSON('/api/plugins/scan', extra ? {extra_exes:[extra]} : {});
    scanCandidates = j.candidates || [];
    const bl = j.builtin || [];
    let html = '';
    if(bl.length)
      html += `<div style="font-size:12px;color:#16a34a;margin-top:6px">✓ 已内置(无需导入): ${bl.map(b=>esc(b.display)).join('、')}</div>`;
    if(!scanCandidates.length){
      html += '<div style="font-size:12px;color:#6b7280;margin-top:6px">没有发现新的 AI 应用。扫不到就手动填 exe 路径再扫一次。</div>';
    } else {
      html += scanCandidates.map((c,i)=>{
        const badge = c.verified ? '<span style="color:#16a34a;font-size:11px">✓ 已验证模板</span>'
                    : '<span style="color:#d97706;font-size:11px">○ 未验证模板(导入后可试)</span>';
        return `<div class="rowline" style="border-top:1px dashed #e5e7eb;padding:6px 0">
          <input type="checkbox" class="pcbx" data-i="${i}" checked>
          <b style="font-size:13px">${esc(c.display)}</b> ${badge}
          <span style="font-size:11px;color:#9ca3af;flex:1">${esc(c.exe||'')}</span>
        </div>`;
      }).join("");
      html += `<div class="rowline" style="margin-top:6px">
        <button id="pbatch">导入选中 (<span id="pbn">${scanCandidates.length}</span>)</button>
        <span id="pbatchmsg" class="msg"></span></div>`;
    }
    area.innerHTML = html;
    setMsg('#pmsg', `发现 ${scanCandidates.length} 个候选` + (bl.length? `,${bl.length} 个已内置`:''), 'msg ok');
    area.querySelectorAll('.pcbx').forEach(cb => cb.onchange = () => {
      const n = area.querySelectorAll('.pcbx:checked').length;
      const bn = document.getElementById('pbn'); if(bn) bn.textContent = n;
    });
    const bb = document.getElementById('pbatch');
    if(bb) bb.onclick = async () => {
      const sel = [...area.querySelectorAll('.pcbx:checked')].map(cb => scanCandidates[+cb.dataset.i].manifest);
      if(!sel.length){ setMsg('#pbatchmsg','先勾选要导入的','msg bad'); return; }
      setMsg('#pbatchmsg','导入中…','msg wait');
      const r = await postJSON('/api/plugins/import_batch', {manifests: sel});
      setMsg('#pbatchmsg', r.message || '', r.ok?'msg ok':'msg bad');
      if(r.results) r.results.forEach(x => console.log('import', x.name, x.ok, x.message));
      loadPlugins();
    };
  }catch(e){ area.innerHTML=''; setMsg('#pmsg','扫描失败:'+e,'msg bad'); }
};
loadPlugins();
</script></body></html>"""
