"use strict";
const $ = id => document.getElementById(id);
const icons = {
  down:"m6 9 6 6 6-6", arrow:"m9 6 6 6-6 6",
  gear:"M10 3h4l1 3 3-1 2 3-2 3v2l2 3-2 3-3-1-1 3h-4l-1-3-3 1-2-3 2-3v-2L4 8l2-3 3 1z M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  house:"m2 11 10-8 10 8 M5 9v12h14V9 M10 21v-7h4v7",
  trend:"m2 6 7 7 5-5 8 10m0-7v7h-7",
  send:"M22 2 2 10l8 4 4 8zM10 14 22 2",
  clock:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2",
  refresh:"M3 11a9 9 0 0 1 16-5l2 3V3m0 6h-6 M21 13a9 9 0 0 1-16 5l-2-3v6m0-6h6",
  search:"M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6",
  plug:"M8 3v5m8-5v5M5 8h14v3a7 7 0 0 1-14 0zM12 18v4",
  layers:"m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  pulse:"M2 12h5l3-9 5 18 3-9h4",
  upload:"M4 14v6h16v-6M12 15V3m-5 5 5-5 5 5",
  chat:"M17 8a8 7 0 1 0-11 8l-1 3 4-2M22 14c0-7-12-7-12 0 0 3 3 5 6 5l4 2-.5-3q2.5-2 2.5-4M14 13h.1M18 13h.1",
  bolt:"M13 2 4 14h7l-1 8L20 9h-8z"
};
document.querySelectorAll("i[data-icon]").forEach(el=>{
  el.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+icons[el.dataset.icon]+'"/></svg>';
});
let summary, tab="all", page=1, requestId=0, timer, messageTimer;
const cities={合肥:"hf",南京:"nj",杭州:"hz",上海:"sh",北京:"bj",广州:"gz",深圳:"sz",苏州:"su",武汉:"wh",成都:"cd",重庆:"cq",西安:"xa",长沙:"cs",郑州:"zz",天津:"tj",青岛:"qd"};
const fmt=new Intl.DateTimeFormat("zh-CN",{timeZone:"Asia/Shanghai",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
const date=stamp=>stamp?fmt.format(new Date(stamp*1000)):"—";
const wan=n=>(n/10000).toLocaleString("zh-CN",{maximumFractionDigits:4})+" 万";
const node=(tag,value,cl="")=>{
  const el=document.createElement(tag); el.textContent=value; el.className=cl; return el;
};
function toast(value){
  const tip=$("toast");
  (document.querySelector("dialog[open]")||document.body).append(tip);
  tip.hidden=false; tip.textContent=value;clearTimeout(messageTimer);
  messageTimer=setTimeout(()=>tip.hidden=true,4100);
}
async function api(path, options={}){
  const res=await fetch("/api/"+path,options);
  const obj=await res.json();
  if(!res.ok)throw new Error(obj.detail||"请求未成功，请检查本机服务。");
  return obj;
}
const post=(path,data)=>api(path,{method:"POST",headers:{"X-Local-Panel":"1","Content-Type":"application/json"},body:JSON.stringify(data)});
function show(id){
  if(!summary)return;
  document.querySelector("dialog[open]")?.close();
  $("toast").hidden=true;
  if(id==="config"){
    $("bots").reset();
    $("wx").checked=summary.webhook; $("ding").checked=summary.ding;
    $("wxurl").placeholder=summary.webhook?"已保存，留空则保留原地址":"粘贴完整的企业微信群机器人地址";
    $("dingurl").placeholder=summary.ding?"已保存，留空则保留原地址":"粘贴已有的钉钉机器人地址";
    $("secret").placeholder=summary.signed?"已保存，留空则保留原密钥":"使用关键词时可留空";
    fields();
  }
  if(id==="location")$("inputCity").value=summary.city;
  if(id==="connect"){
    const code=cities[summary.city];
    $("visit").href=code?"https://m.ke.com/"+code+"/ershoufang":"https://m.ke.com/city/";
  }
  if(id==="upload"){
    $("import").reset();
    $("importTip").textContent="当前监控"+summary.city+"。"+(summary.webhook||summary.ding?"本次识别到的降价将推送到已启用的群。":"未开启推送渠道，本次降价只在本机记录。");
  }
  $(id).showModal();
}
function fields(){
  $("wxfields").hidden=!$("wx").checked; $("dingfields").hidden=!$("ding").checked;
  $("clearLabel").hidden=!summary.signed;
}
$("wx").onchange=$("ding").onchange=fields;
for(const name of Object.keys(cities)){
  const choice=node("button",name); choice.type="button"; choice.onclick=()=>$("inputCity").value=name;
  $("popular").append(choice);
}
for(const el of document.querySelectorAll("[data-open]"))el.onclick=()=>show(el.dataset.open);
for(const el of document.querySelectorAll(".close"))el.onclick=()=>el.closest("dialog").close();
for(const el of document.querySelectorAll("dialog"))el.onclose=()=>{if(el.id==="config")$("bots").reset()};
async function save(data){
  try{
    await post("settings",data);
    document.querySelector("dialog[open]")?.close();
    page=1;$("search").value="";$("filter").value="all";
    await refresh();toast("监控设置已保存");
  }catch(e){toast(e.message)}
}
$("pick").onsubmit=e=>{
  e.preventDefault();save({city:$("inputCity").value.trim(),wx:summary.webhook,ding:summary.ding});
};
$("bots").onsubmit=e=>{
  e.preventDefault();save({city:summary.city,wx:$("wx").checked,ding:$("ding").checked,
    webhook:$("wxurl").value.trim(),ding_url:$("dingurl").value.trim(),ding_secret:$("secret").value.trim(),clear_secret:$("clear").checked});
};
$("copy").onclick=async()=>{
  try{const data=await post("pair",{}); await navigator.clipboard.writeText(data.token);toast("接收令牌已复制，请在扩展中粘贴");}
  catch{toast("复制失败，请允许本机页面写入剪贴板。")}
};
$("import").onsubmit=async e=>{
  e.preventDefault();
  const file=$("file").files[0];
  const btn=e.submitter;
  if(!file||!/[.](csv|html?)$/i.test(file.name))return toast("请选择表格或网页文件。");
  btn.disabled=true;btn.textContent="正在校验并导入…";
  try{
    const r=await api("import/"+(file.name.toLowerCase().endsWith(".csv")?"csv":"html"),
      {method:"POST",headers:{"X-Local-Panel":"1","X-File-Time":String(file.lastModified)},body:file});
    $("upload").close();page=1; await refresh();
    toast("已更新 "+r.updated+" 条，降价 "+r.drops+" 条，跳过 "+r.skipped+" 条。");
  }catch(err){toast(err.message)}finally{btn.disabled=false;btn.textContent="确认导入"}
};
function detail(item){
  const body=$("detailBody");
  body.replaceChildren(node("h3",item.title||item.listing_id));
  function row(key,value){
    const line=node("div","","row");line.append(node("span",key),node("b",value));body.append(line);
  }
  row("房源编号",item.listing_id);
  row("挂牌总价",wan(item.old_yuan)+" → "+wan(item.price_yuan));
  row("调价时间",item.changed_at?date(item.changed_at):"数据源未提供");
  if(!item.changed_at)row("采集时间",date(item.stamp));
  row("本机接收",date(item.received_at));
  for(const [key,label] of [["wx","企业微信"],["ding","钉钉"]]){
    if(item[key])row(label,item[key+"_at"]?date(item[key+"_at"]):item[key+"_error"]||"排队中");
  }
  if(!item.ding&&!item.wx)row("通知","仅本机记录");
  if(item.sent_at){
    row("接收至全部确认",Math.max(0,item.sent_at-item.received_at).toFixed(2)+" 秒");
    if(item.changed_at)row("调价至全部确认",Math.max(0,item.sent_at-item.changed_at).toFixed(2)+" 秒");
  }
  if(item.url){const a=node("a","查看贝壳房源 ↗","button full");a.href=item.url;a.target="_blank";a.rel="noreferrer";body.append(a)}
  show("detail");
}
function renderRows({items,count}){
  const home=tab==="all";
  $("sectionTitle").textContent=home?"降价动态":"已记录房源";
  $("filter").hidden=!home;
  $("empty").hidden=items.length>0;
  const filtered=$("search").value||home&&$("filter").value!=="all";
  $("emptyTitle").textContent=filtered?"没有符合条件的记录":summary.total&&home?"暂未发现降价":"等待房源数据";
  $("emptyText").textContent=filtered?"请尝试其他关键词或筛选条件。":summary.total&&home?"已保存的房源再次同步时会自动比价。":"先同步贝壳列表或导入房源表，建立首次比价记录。";
  $("empty").querySelector(".actions").hidden=!!filtered;
  $("table").replaceChildren();
  $("pager").hidden=count<1&&page===1;
  $("count").textContent="共 "+count.toLocaleString()+" 条";
  $("page").textContent=page+" / "+Math.max(1,Math.ceil(count/20));
  $("prev").disabled=page===1;$("next").disabled=page*20>=count;
  if(!items.length)return;
  const table=node("table",""),th=table.createTHead().insertRow(),body=table.createTBody();
  for(const name of home?["房源","降后总价","降幅","发现时间","推送状态"]:["房源","最新总价","报价时间","详情"])th.append(node("th",name));
  for(const item of items){
    const tr=body.insertRow();
    tr.insertCell().append(node("strong",item.title||"未提供小区名"),node("small",[item.city,item.district,item.listing_id].filter(Boolean).join(" · ")));
    tr.insertCell().textContent=wan(item.price_yuan);
    if(home){
      const drop=item.old_yuan-item.price_yuan;
      tr.insertCell().append(node("strong","↓ "+wan(drop),"ok"),node("small",(100*drop/item.old_yuan).toFixed(2)+"%"));
      tr.insertCell().textContent=date(item.received_at);
      const status=item.sent_at?"已推送":item.wx_error||item.ding_error?"重试中":item.ding||item.wx?"待推送":"仅记录";
      const link=node("button",status+" ›","show");link.onclick=()=>detail(item);
      const cell=tr.insertCell();cell.append(link);
      if(item.changed_at&&item.daytime&&(item.ding||item.wx)&&(item.sent_at||summary.now)-item.changed_at>25)cell.append(node("small","已超时","alert"));
    }else{
      tr.insertCell().textContent=date(item.stamp);
      const a=node("a",item.url?"查看 ↗":"—");if(item.url){a.href=item.url;a.target="_blank";a.rel="noreferrer"}tr.insertCell().append(a);
    }
  }
  $("table").append(table);
}
function render(result){
  summary=result.summary;
  const s=summary,m=s.meta;
  const errors=[m.feed_error,m.page_error,m.wx_error,m.ding_error].filter(Boolean);
  $("warning").hidden=!errors.length;
  $("warning").textContent=errors.join("　");
  $("name").textContent=s.city;
  $("period").textContent=s.day?"白天时段":"夜间时段";
  $("source").textContent=errors.length?"需要检查":s.feed&&m.feed_ok||result.pages&&m.page_ok?"自动拉取中":s.total?"已建立比价记录":"等待数据接入";
  $("source").className=!errors.length&&(s.total||m.feed_ok)?"ok":"";
  for(const key of ["total","today","accepted","pending"])$(key).textContent=s[key].toLocaleString("zh-CN");
  $("coverage").textContent=s.measured?(100*s.on_time/s.measured).toFixed(1)+"%":"—";
  $("sample").textContent=s.measured?s.on_time+" / "+s.measured:"暂无样本";
  $("sync").textContent=m.last_input?date(m.last_input):"暂无记录";
  $("feed").textContent=s.feed?"增量接口":result.pages?"指定列表":"未配置";
  for(const [id,on] of [["wxstatus",s.webhook],["dingstatus",s.ding]]){
    $(id).textContent=on?"已开启":"未开启";$(id).className=on?"ok":"";
  }
  renderRows(result);
}
async function refresh(){
  const id=++requestId;
  const args=new URLSearchParams({state:tab==="all"?$("filter").value:tab,q:$("search").value.trim(),page});
  try{const result=await api("dashboard?"+args);if(id===requestId)render(result)}
  catch{if(id===requestId){$("source").textContent="连接中断";$("source").className="";$("warning").hidden=false;$("warning").textContent="无法连接本机监控服务，正在重试。"}}
}
for(const button of document.querySelectorAll("[data-tab]")){
  button.onclick=()=>{
    tab=button.dataset.tab;page=1;$("search").value="";$("filter").value="all";
    document.querySelectorAll("[data-tab]").forEach(el=>el.classList.toggle("active",el===button));
    refresh();
  };
}
$("prev").onclick=()=>{page--;refresh()};$("next").onclick=()=>{page++;refresh()};
$("refresh").onclick=async()=>{await refresh();toast("已刷新本机记录")};
$("search").oninput=()=>{page=1;clearTimeout(timer);timer=setTimeout(refresh,250)};
$("filter").onchange=()=>{page=1;refresh()};
function clock(){$("clock").textContent="北京时间  "+date(Date.now()/1000).slice(-8)}
clock();refresh();setInterval(clock,1000);setInterval(()=>{if(!document.hidden)refresh()},5000);
