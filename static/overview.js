"use strict";
const $ = id => document.getElementById(id);
const show = (id, text) => { $(id).textContent = text; };
const date = new Intl.DateTimeFormat("zh-CN", {timeZone:"Asia/Shanghai",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
const format = time => date.format(new Date(time * 1000));
let stats;

function draw(tag, attrs, text = "") {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k,v] of Object.entries(attrs)) el.setAttribute(k, v);
  el.textContent = text;
  $("bars").append(el);
  return el;
}

function chart(){
  if (!stats) return;
  const hours = Number($("hours").value);
  const values = stats.hourly.slice(-hours);
  const count = values.reduce((a,b) => a+b, 0);
  $("empty").hidden = count > 0;
  $("graph").hidden = !count;
  if(!count){
    show("title", stats.total ? "这段时间暂无降价记录" : "等待房源数据");
    show("hint", stats.total ? "有新降价时，趋势图会自动更新。" : "尚未收到房源。首次同步现价后，系统会开始比价。");
    return;
  }
  const step = 600 / hours;
  const high = Math.max(...values);
  $("bars").replaceChildren();
  draw("line",{x1:18,x2:622,y1:184,y2:184,stroke:"#d6e2df"});
  for(const [i,v] of values.entries()){
    const x = 20 + (i+0.5)*step;
    const height = 148*v/high;
    const hour = format(stats.now - (hours-1-i)*3600).slice(-8,-6);
    const bar = draw("rect", {x:x-step*0.28,y:184-height,width:step*0.56,height,rx:3,fill:"#128671"});
    const title=document.createElementNS("http://www.w3.org/2000/svg","title");
    title.textContent=hour+" 时发现 "+v+" 条降价";
    bar.append(title);
    if(v && (v < 1000 || hours < 24)) draw("text",{x,y:173-height},v);
    if(i%Math.ceil(hours/8)===0)draw("text",{x,y:209},hour+"时");
  }
  show("caption","最近 "+hours+" 小时发现 "+count+" 条降价，单小时最多 "+high+" 条。");
}

async function refresh(){
  if($("refresh").disabled) return;
  $("refresh").disabled=true;
  try {
    const res=await fetch("api/summary",{cache:"no-store",signal:AbortSignal.timeout(8000)});
    if(!res.ok)throw new Error();
    const s=stats=await res.json();
    show("name",s.city);
    show("period",s.day?"白天时段":"夜间时段");
    show("source",s.warning?"需要检查":s.total?"已建立比价记录":"等待数据接入");
    $("source").className=s.total&&!s.warning?"ok":"";
    for(const key of ["total","today","accepted","pending"])show(key,s[key].toLocaleString("zh-CN"));
    show("coverage",s.measured?(100*s.on_time/s.measured).toFixed(1)+"%":"—");
    show("sample",s.measured?s.on_time+" / "+s.measured:"暂无样本");
    show("sync",s.checked?format(s.checked):"暂无记录");
    show("feed",s.automatic?"已配置":"未配置");
    show("push",s.notifications?"已开启":"未开启");
    show("updated",format(s.now).slice(-8)+" 更新");
    show("clock","北京时间　"+format(s.now).slice(0,-3));
    $("warning").hidden=!s.warning;
    show("warning","数据源或推送渠道出现异常，请到管理面板查看详情。");
    chart();
  }catch{
    $("warning").hidden=false;
    show("warning","暂时无法获取最新统计，正在重试。");
    show("source","连接中断");
    $("source").className="";
  }finally{
    $("refresh").disabled=false;
  }
}
$("hours").onchange=chart;
$("refresh").onclick=refresh;
refresh();
setInterval(()=>{if(!document.hidden)refresh()},10000);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
