/* Tally: the words on the page, Chinese first. */

const LS_LANG = "tally.lang.v1";

/* key: [Chinese, English] */
const WORDS = {
  "nav": ["页面", "Pages"],
  "view.overview": ["总览", "Overview"],
  "view.names": ["型号", "Models"],
  "view.cache": ["缓存", "Cache"],
  "view.sessions": ["会话", "Sessions"],
  "view.calls": ["明细", "Calls"],

  "machine": ["机器", "Machine"],
  "machine.all": ["全部机器", "All machines"],
  "range": ["时间", "Time"],
  "range.today": ["今天", "Today"],
  "range.24h": ["24 小时", "24 h"],
  "range.7d": ["7 天", "7 d"],
  "range.30d": ["30 天", "30 d"],
  "range.more": ["更多", "More"],
  "range.all": ["全部", "All time"],
  "range.custom": ["选日期", "Custom"],
  "range.from": ["从", "From"],
  "range.to": ["到", "To"],
  "tool": ["工具", "Tool"],
  "filter.clear": ["不再只看 {name}", "Stop showing only {name}"],
  "filter.clearAll": ["清掉筛选", "Clear filters"],
  "settings": ["调整显示", "What is shown"],
  "lang": ["语言", "Language"],
  "tz": ["时区", "Time zone"],
  "tz.more": ["其他", "More"],
  "close": ["关闭", "Close"],

  "cost.none": ["没有价格", "No price"],
  "cost.free": ["免费", "Free"],

  "figures": ["看哪个数", "Which figure"],
  "fig.cost": ["折算金额", "API value"],
  "fig.tokens": ["用量", "Tokens"],
  "fig.speed": ["速度", "Speed"],
  "fig.first": ["首次响应", "First token"],
  "fig.calls": ["调用次数", "Calls"],
  "fig.hit": ["缓存命中", "Cache hits"],
  "fig.output": ["输出", "Output"],
  "fig.read": ["读缓存", "Cache read"],
  "fig.write": ["写缓存", "Cache write"],
  "fig.fresh": ["没命中", "Uncached"],
  "head.hit": ["缓存命中", "Hits"],
  "head.read": ["读缓存", "Read"],
  "head.write": ["写缓存", "Write"],
  "head.fresh": ["没命中", "Uncached"],
  "unit.speed": ["/秒", "/s"],
  "unit.tokens": ["token", "tokens"],
  "unit.sec": ["秒", "s"],
  "total": ["合计", "Total"],
  "company.other": ["其他", "Other"],
  "chart.none": ["没有用量", "No usage"],
  "times.whole": ["没有记录首次响应，速度里含等待的时间", "The first token is not recorded, so the speed includes the wait"],
  "times.none": ["没有记录速度和首次响应", "Speed and first token are not recorded"],

  "shown.figures": ["显示哪些数", "Figures"],
  "shown.parts": ["显示哪些内容", "Parts"],
  "shown.order": ["模型怎么排", "Models"],
  "shown.grouped": ["按公司分", "By company"],
  "shown.flat": ["排在一起", "All together"],
  "shown.move": ["移动{name}：拖动，或按上下键", "Move {name}: drag, or use the arrow keys"],
  "shown.reset": ["恢复原样", "Back to the start"],
  "part.chart": ["走势图", "Chart"],
  "part.models": ["模型", "Models"],
  "part.machines": ["机器", "Machines"],
  "part.tools": ["工具", "Tools"],
  "sorted.up": ["从小到大", "smallest first"],
  "sorted.down": ["从大到小", "largest first"],

  "by.model": ["模型", "Models"],
  "models.more": ["另外 {n} 个模型", "{n} more models"],
  "less": ["收起", "Show fewer"],
  "sync.now": ["刚刚同步", "Synced just now"],
  "sync.ago": ["{ago}前同步", "Synced {ago} ago"],
  "sync.stale": ["{ago}没同步了", "Silent for {ago}"],
  "sync.never": ["还没同步过", "Never synced"],
  "account.note": ["整个账号的用量，分不到哪台机器", "The whole account, not one machine"],
  "ago.min": ["{n} 分钟", "{n} min"],
  "ago.hour": ["{n} 小时", "{n} h"],
  "ago.day": ["{n} 天", "{n} days"],

  "names.rare": ["新出现和特别的型号", "New and unusual"],
  "names.used": ["这段时间返回过的型号", "Model IDs that answered"],
  "names.first": ["第一次见到", "First seen"],
  "names.last": ["最后一次", "Last seen"],
  "names.new": ["新", "New"],
  "names.trial": ["灰度", "Trial"],
  "names.variant": ["变体", "Variant"],
  "names.swapped": ["换了型号", "Swapped"],
  "names.trial.note": ["返回的名字自己写着试用或预览", "The ID itself says trial or preview"],
  "names.variant.note": ["返回的名字比公开的型号多一截，可能是灰度、专用版本或内部路由", "The ID has more in it than the published one: a gradual rollout, a special build or an internal route"],
  "names.swapped.note": ["请求的和返回的不是同一个型号", "Another model answered than the one asked for"],
  "names.calls": ["一共调用", "Calls so far"],
  "names.now": ["这段时间", "In the time picked"],
  "names.asked": ["请求的型号", "Asked for"],
  "names.public": ["公开的名字", "Published as"],
  "names.company": ["公司", "Company"],
  "app.open": ["在窗口里打开", "Open in a window"],
  "app.settings": ["Mac 应用的设置…", "Settings of the Mac app…"],
  "effort": ["思考强度", "Effort"],
  "effort.none": ["没有记录", "Not recorded"],
  "act.names": ["看返回的型号", "See the model IDs"],
  "d.answered": ["返回的型号", "Answered by"],

  "cache.mix": ["钱花在哪", "Where the value goes"],

  "sessions": ["会话", "Sessions"],
  "projects": ["项目", "Projects"],
  "project.none": ["没有记录项目", "No project recorded"],
  "search.sessions": ["搜会话、项目、模型", "Search sessions, projects, models"],
  "sort": ["排序", "Sort"],
  "sort.tokens": ["用量最多", "Most tokens"],
  "sort.last": ["最近", "Latest"],
  "sort.time": ["最近", "Latest"],
  "sort.cost": ["折算最贵", "Highest value"],
  "sort.duration": ["最慢", "Slowest"],
  "sessions.capped": ["只列用量最多的 {n} 个会话", "Only the {n} largest sessions are listed"],
  "more": ["再显示 {n} 条，还剩 {left} 条", "Show {n} more of {left}"],
  "more.last": ["再显示 {n} 条", "Show {n} more"],
  "calls.capped": ["只列前 {n} 条，搜索或换时间可以找到其余的", "First {n} only; search or change the dates for the rest"],
  "count.calls": ["{n} 次调用", "{n} calls"],
  "kind.compaction": ["压缩上下文", "Compaction"],
  "kind.day": ["整天合计", "Whole day"],
  "kind.session": ["整个会话合计", "Whole session"],
  "kind.memory": ["整理记忆", "Memory"],
  "kind.other": ["其他", "Other"],

  "d.calls": ["调用", "Calls"],
  "d.sessions": ["会话", "Sessions"],
  "d.span": ["从头到尾", "Start to end"],
  "d.duration": ["耗时", "Duration"],
  "d.speedValue": ["{n} token/秒", "{n} tokens/s"],
  "d.model": ["模型", "Model"],
  "d.project": ["项目", "Project"],
  "d.time": ["时间", "Time"],
  "d.session": ["会话", "Session"],
  "act.details": ["价格和明细", "Price and details"],
  "act.calls": ["看每一次调用", "See every call"],
  "act.session": ["只看这个会话", "Only this session"],

  "price": ["每百万 token 的价格", "Price per million tokens"],
  "price.set": ["填价格", "Set a price"],
  "price.edit": ["改价格", "Change the price"],
  "price.save": ["保存价格", "Save price"],
  "price.reported": ["工具自己报的价钱", "Reported by the tool itself"],
  "price.input": ["输入", "Input"],
  "price.missing": ["填价格：", "Set a price:"],

  "empty": ["这段时间没有用量", "No usage in this time"],
  "empty.filtered": ["这样筛选下没有用量", "Nothing matches these filters"],
  "empty.search": ["没有搜到", "Nothing found"],
  "empty.30d": ["看 30 天", "Show 30 days"],
  "down": ["连不上服务器", "Cannot reach the server"],
  "down.old": ["连不上服务器，下面是 {time} 的数字", "Cannot reach the server; these numbers are from {time}"],
  "error": ["服务器出错了：{msg}", "The server failed: {msg}"],
  "retry": ["重试", "Try again"],
  "saveFailed": ["没存上：{msg}", "Not saved: {msg}"],
  "loading": ["正在读取", "Loading"],
};

let picked = null;
try { picked = localStorage.getItem(LS_LANG); } catch { /* private mode */ }
let lang = picked || (navigator.languages?.some((x) => x.startsWith("zh")) ? "zh" : "en");

export const getLang = () => lang;

/** What the page starts in where nobody has picked a language yet. */
export const startIn = (next) => { if (!picked && next) setLang(next); };

export function setLang(next) {
  picked = next;
  lang = next === "en" ? "en" : "zh";
  try { localStorage.setItem(LS_LANG, lang); } catch { /* not remembered, still switched */ }
}

export function t(key, values = {}) {
  const word = WORDS[key];
  if (!word) return key;
  return word[lang === "en" ? 1 : 0].replace(/\{(\w+)\}/g, (_, name) => values[name] ?? "");
}
