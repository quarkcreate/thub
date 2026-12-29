const fs = require("fs"), assert = require("node:assert/strict");
const html = fs.readFileSync(__dirname + "/../../ui.html", "utf8");
assert.match(html, /<dialog id="tasks"/);
assert.match(html, /<details id="userInboxBox"/);
const src = html.match(/\/\/ PURE-BEGIN[\s\S]*?\/\/ PURE-END/)[0];
eval(html.match(/\/\/ I18N-BEGIN[\s\S]*?\/\/ I18N-END/)[0]);
LANG = "zh";
eval(src);
assert.equal(taskOverview([{status:"进行中"},{status:"受阻",owner:"gem"}],[{name:"qa",queued:2}]), "任务：进行中 1 · 卡住 2（gem、qa 2 条没送到）");
assert.equal(taskOverview([],[]), "任务：进行中 0 · 卡住 0");
assert.equal(bottomGap({scrollHeight:800,scrollTop:390,clientHeight:400}),10);
assert.equal(bottomGap({scrollHeight:800,scrollTop:100,clientHeight:400}),300);
const notices = attachmentNotices({bad:["a；b", "<img>"],soft:["c; d","e"]}, []);
assert.match(notices, /<span>a；b；<\/span><span>&lt;img&gt;<\/span>/);
assert.match(notices, /<div>c; d<\/div><details><summary>还有 1 个<\/summary>/);
assert.ok(!notices.includes("<img>"));
console.log("9 checks passed");
let onScroll, onResize;
const frames = [];
function requestAnimationFrame(cb) { frames.push(cb); }
function flushFrame() {
  assert.equal(frames.length, 1, "重复尺寸通知必须合并");
  frames.shift()();
}
class ResizeObserver {
  constructor(cb) { onResize = cb; }
  observe() {}
}
eval(html.slice(html.indexOf("function frameResizeObserver("),html.indexOf("// 老版本 WebKit")));
const screen = {clientHeight:500, scrollHeight:1200, scrollTop:700,
  closest:()=>null, addEventListener:(_,cb)=>{onScroll=cb;}};
watchBottom(screen);
onScroll();
screen.clientHeight=350;
onResize();
onResize();
assert.equal(screen.scrollTop,700, "通知期间不能写 scrollTop");
flushFrame();
assert.equal(screen.scrollTop,1200);
screen.scrollTop=125;
onScroll();
screen.clientHeight=250;
onResize();
flushFrame();
assert.equal(screen.scrollTop,125);
console.log("resize checks passed");
