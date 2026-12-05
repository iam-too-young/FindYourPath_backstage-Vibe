// 知前带后 · 前端状态机与渲染 v3.4
// v3.3 修复真正的 bug：经历「逐一淡入后又逐一消失」是纯 CSS 问题
//   （.excerpt.fade-item 曾写成 opacity:0 + animation backwards，动画播完回落 opacity:0），
//   已在 styles.css 改为 .fade-item{animation:fadeUp ... both}，终态永久保留。
// v3.4 三项界面优化：
//   ① 路径阶段（phasePath）不再展示搜集到的文献：setPhase 直接隐藏经历区。
//   ② 搜索范围（时间 / 作者筛选）移到首页「说出困惑」输入区，检索前就设定；
//      弹窗内只保留结果提示，不再出现筛选控件。
//   ③ 用户自主终止泡泡后，不再提示「在 q1 后终止」这类话：不传终止节点、
//      不显示 truncatedNote、日志用中性措辞；后端 prompt 同步去掉终止措辞。
// 主流程：点击「开始拆解」→ 开弹窗（背景模糊）→ 经历卡片逐一淡入并保持可见
//   → 自动进入中央问题 + GameCenter 风格气球（分岔阶段整块隐藏真人经历）
//   → 自主终止或泡泡走完 → 弹窗缩小成小卡片「正在显示路径」（不展示文献）
//   → 结果页，路径带动画逐一展开
// 泡泡规则：4-6 环、每环 3 个气球（2 具体处境 + 1 自定义）、每环都可自定义
// 保留：三级资料链路、runId 竞态、直出规则、来源提醒、
//       自定义继续子树、筛选、导出 PNG、人文关怀、prompt 编辑入口
// 注：顶部可见日志窗口已移除（详见 DEBUG_TRACE 说明），轨迹埋点默认静默。
// v0.9.2：三态主题（随系统 / 浅色 / 深色）+ 可拖动常驻悬浮泡泡 +「我」外观设置。
//   主题状态机与泡泡拖动都在 index.html 的 head 内联脚本里（首帧定色、不依赖后端接口），
//   本文件负责水滴跟随、UA 同步、设置项 UI 与状态的两向同步。
//   深色只由系统偏好或用户显式选择决定，没有任何按现实时间的降级判断。
// v0.9.3：拆解流程弹窗禁止点遮罩 / Esc 误关（保留右上角 ✕ 作为失败时的显式出口）。
// v0.9.4：右上角 ✕ 增加二次确认「退出本次？已消耗额度不退回」，防止手滑作废整轮拆解。
// v0.9.7：自定义文本即时预检（少于 80 字 + 防广告导流）。回车与「下一步」共用单入口，
//   任何拦截都给明确提示并保留输入/焦点，绝不静默卡住；公开前再兜一次本地预检。
//   后端在 plaza_publish 把各环 customText 并进「同一次」内容安全审核，不增加调用。
// v0.9.8 三项修订：
//   ① 结果页不再被切 tab 顶掉：presentResult 置 resultShown，切回 coach 时恢复；
//      主动点「回首页」才清标记。cancelFlow/abortFlow/start 都会归零。
//   ② 敏感词检测改为真正词库驱动：/api/status 下发 DB+文件词库（零新增请求、零额度），
//      点自定义提交那一刻本地匹配，命中就不让过下一环；不再用前端自造的导流正则。
//   ③ 「← 上一步」一轮最多 50 次，点满隐藏按钮且重绘时不再显示回来。
'use strict';

// 首帧已按「真实设备 UA + 窗口宽度」定好 data-ua；窗口跨断点时再同步一次。
// 真实移动设备（含平板）始终保留移动布局，桌面浏览器拖窄窗口也能切到移动版。
(function syncUa() {
  const root = document.documentElement;
  const native = root.getAttribute('data-ua-native') || root.getAttribute('data-ua');
  let timer;
  window.addEventListener('resize', () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      root.setAttribute('data-ua',
        (native === 'mobile' || window.innerWidth <= 620) ? 'mobile' : 'desktop');
    }, 120);
  }, { passive: true });
})();

// API 根地址：同源相对路径。前后端分离时只改这里 + 后端开 CORS。
const API_BASE = '';

const $ = id => document.getElementById(id);
const MAX_DEPTH = 6;      // 与 server.js 一致：可超过 3 环，小于 7 环
const MAX_BUBBLES = 3;    // 与 server.js 一致：每层 3 个气泡（小于 4 个）
const PATH_MIN_SHOW = 900;   // 「正在显示路径」过渡至少停留，避免一闪而过
// v0.9.8：「← 上一步」在一轮拆解里最多点 50 次，点满后隐藏该按钮。
// 计数随 start()/cancelFlow()/abortFlow() 归零，跨轮互不影响。
const MAX_BACK_CLICKS = 50;
// 后端 /api/status 下发的敏感词表（DB + 文件词库，admin 可维护）。
// 提交自定义那一刻本地匹配，命中就不让过下一环；零网络、零额度、不卡住。
let GUARD_WORDS = [];

const state = {
  // 无预置模式：服务连不上就停止，不允许用任何内置资料继续加载。
  serviceReady: false,     // init 探测 /api/status 成功后才为 true
  excerptSource: 'zhihu',  // 真实知乎检索；model 分支仅保留给独立 /api/model-excerpts 接口
  flow: 'guided',          // guided | direct
  query: '',
  runKey: '',              // 服务端生成的全局唯一流程标识；runId 前端自增只做竞态保护
  excerpts: [],
  intent: null,
  tree: null,
  treeDepth: MAX_DEPTH,
  currentNode: null,
  trail: [],
  customText: '',
  result: null,
  resultShown: false,      // v0.9.8：结果页是否已呈现且未被主动离开（切 tab 回来据此恢复）
  categories: [],
  status: { deepseek: false },
  // v3.0 新增：视图与弹窗阶段
  view: 'home',            // home | result
  phase: 'none',           // none | excerpts | bubbles | path（弹窗内过渡）
  fadeDone: false,         // 经历卡片已全部淡入并保持可见
  pipelineDone: false,     // AI 管线（诊断 / 泡泡树 / 直出路径）已全部就绪
  directReady: false,
  bubbleLocked: false,
  bubbleSeen: false,       // 本轮是否已出现过泡泡：首轮缓缓飘上，之后用原动效
  transitioning: false,
  pathPending: false,      // 路径过渡进行中：抑制底部 loading 条
  backClicks: 0            // 本轮「← 上一步」已点击次数
};

// 流程代数：每次「开始拆解」+1。异步返回后若代数已变，旧结果必须丢弃
let runId = 0;
function isStale(id) { return id !== runId; }

// ---------- 运行轨迹（前端日志窗口已移除）----------
// 用户要求去掉页面上的日志窗口。这里保留 log() / logDebug() 的同名函数，
// 让全流程 60+ 处轨迹埋点继续可用，但默认完全静默、不再触碰任何 DOM。
// 需要排查问题时把 DEBUG_TRACE 改成 true，轨迹会写入浏览器控制台（无 UI）。
const DEBUG_TRACE = false;
function log(type, text) {
  if (DEBUG_TRACE && window.console && console.debug) {
    console.debug('[zhiqian/' + type + '] ' + text);
  }
}
function logDebug(prefix, d) {
  if (!DEBUG_TRACE || !d) return;
  if (d.ruleOverride) log('decision', '确定性规则命中：概率/结果评估类 → 强制直出路径');
  log('req', prefix + ' 发送 → ' + d.model + ' ｜ system ' + d.systemChars + ' 字 / user ' + d.userChars + ' 字');
  log('info', '  请求片段：' + String(d.requestPreview || '').replace(/\s+/g, ' ').slice(0, 200));
  log('res', prefix + ' 返回 ← ' + d.responseChars + ' 字 / ' + d.elapsedMs + 'ms' +
    (d.usage && d.usage.total_tokens ? ' ｜ tokens ' + d.usage.total_tokens : ''));
  log('info', '  返回片段：' + String(d.responsePreview || '').replace(/\s+/g, ' ').slice(0, 240));
}

const API = {
  async status() { return (await fetch(API_BASE + '/api/status')).json(); },
  // 「先试着」示例困惑：纯读库（人工在 admin 维护），零额度消耗
  async tryThis() { return (await fetch(API_BASE + '/api/try-this')).json(); },
  async excerpts(query, count) {
    const r = await fetch(API_BASE + '/api/excerpts', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, count: count || 8, runId: String(runId) })
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'EXCERPTS_FAILED');
    return (await r.json());   // { excerpts, source, debug, runId, quota }
  },
  async modelExcerpts(query, count) {
    const r = await fetch(API_BASE + '/api/model-excerpts', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, count: count || 6, runId: String(runId),
                             runKey: state.runKey })
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'MODEL_EXCERPTS_FAILED');
    return (await r.json());
  },
  async analyze(query, excerpts) {
    const r = await fetch(API_BASE + '/api/analyze', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, excerpts, runId: String(runId),
                             runKey: state.runKey })
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'ANALYZE_FAILED');
    return (await r.json());
  },
  async path(query, excerpts, answers, intent) {
    const r = await fetch(API_BASE + '/api/path', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, excerpts, answers, intent, runId: String(runId),
                             runKey: state.runKey })
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'PATH_FAILED');
    return (await r.json());
  },
  async branch(query, excerpts, intent) {
    const r = await fetch(API_BASE + '/api/branch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, excerpts, intent: intent || {}, runId: String(runId),
                             runKey: state.runKey })
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'BRANCH_FAILED');
    return (await r.json());
  },
  // ---- 模块「我」：会话 / 额度 / 账号 ----
  async session() {
    const r = await fetch(API_BASE + '/api/session', { credentials: 'include' });
    return r.json();
  },
  async quota() {
    const r = await fetch(API_BASE + '/api/quota', { credentials: 'include' });
    return r.json();
  },
  async account() {
    const r = await fetch(API_BASE + '/api/account', { credentials: 'include' });
    return r.json();
  },
  async login(username, password) {
    await API.session();  // 确保 csrftoken Cookie 就绪
    const r = await fetch(API_BASE + '/api/login', {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
      body: JSON.stringify({ username, password })
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'LOGIN_FAILED');
    return d;
  },
  async logout() {
    await API.session();
    const r = await fetch(API_BASE + '/api/logout', {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() }
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'LOGOUT_FAILED');
    return d;
  },
  async register(username, password) {
    await API.session();
    const r = await fetch(API_BASE + '/api/register', {
      method: 'POST', credentials: 'include',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
      body: JSON.stringify({ username, password })
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'REGISTER_FAILED');
    return d;
  },
  // ---- 模块「困惑广场」：列表 / 详情 / 公开 / 撤回 / 举报 ----
  async plazaList(sort) {
    const url = API_BASE + '/api/plaza' + (sort ? '?sort=' + encodeURIComponent(sort) : '');
    return (await fetch(url, { credentials: 'include' })).json();
  },
  async plazaMine() {
    const r = await fetch(API_BASE + '/api/plaza/mine', { credentials: 'include' });
    return r.json();
  },
  async plazaLike(id) {
    const r = await fetch(API_BASE + '/api/plaza/like', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'PLAZA_LIKE_FAILED');
    return d;
  },
  async plazaDetail(id) {
    const r = await fetch(API_BASE + '/api/plaza/detail?id=' + encodeURIComponent(id));
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'PLAZA_DETAIL_FAILED');
    return d;
  },
  async plazaPublish(payload) {
    const r = await fetch(API_BASE + '/api/plaza/publish', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'PLAZA_PUBLISH_FAILED');
    return d;
  },
  async plazaDelete(id) {
    const r = await fetch(API_BASE + '/api/plaza/delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'PLAZA_DELETE_FAILED');
    return d;
  },
  async plazaReport(payload) {
    const r = await fetch(API_BASE + '/api/plaza/report', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || d.code || 'PLAZA_REPORT_FAILED');
    return d;
  }
};

// Django register 接口保留 CSRF 校验（未加 csrf_exempt）：/api/session 会下发 csrftoken Cookie
function csrfToken() {
  const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : '';
}

// ---------- 通用 UI ----------
function show(id) { $(id).classList.remove('hidden'); }
function hide(id) { $(id).classList.add('hidden'); }
function loading(on, text) {
  // path 阶段由弹窗内的「正在显示路径」承担反馈，不再叠一层底部 loading 条
  if (on && (state.phase === 'path' || state.pathPending)) return;
  if (on) { $('loadingText').textContent = text || 'AI 正在思考…'; show('loading'); }
  else hide('loading');
}
let toastTimer;
function toast(msg, ms) {
  $('toast').textContent = msg; show('toast');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => hide('toast'), ms || 2600);
}
function esc(s) {
  return String(s || '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
// 后端错误码一律翻译成人话：前端页面 / 日志都不再出现 QUOTA_XXX 这类内部代码。
const ERR_MESSAGES = {
  QUOTA_GLOBAL_EXHAUSTED: '全站今日额度已用完，明天 0 点自动恢复，请稍后再试',
  QUOTA_SESSION_EXHAUSTED: '你今日的拆解额度已用完，明天 0 点恢复',
  INSUFFICIENT_BALANCE: 'AI 服务余额不足，流程已停止，请联系管理员',
  NO_SESSION: '会话还没准备好，请刷新页面重试',
  QUERY_REQUIRED: '请先写下你的困惑',
  EMPTY_MATERIALS: '这次没有拿到可用的参考资料，流程已停止，请换个困惑重试',
  NO_EXCERPTS: '这次没有检索到相关资料，请换个困惑试试',
  ZHIHU_SEARCH_FAILED: '知乎检索暂时失败，请稍后重试',
  ZHIHU_REQUEST_FAILED: '知乎检索暂时失败，请稍后重试',
  DEEPSEEK_NOT_CONFIGURED: 'AI 服务尚未配置，流程已停止，请联系管理员',
  NO_CATEGORIES_FROM_SERVICE: '意图分类体系加载失败，请刷新页面重试',
  ANALYZE_FAILED: '问题诊断失败，请重试',
  BRANCH_FAILED: '泡泡生成失败，请重试',
  PATH_FAILED: '路径生成失败，请重试',
  PATH_GENERATION_FAILED: '路径生成失败，请重试',
  NO_RUN: '找不到这次的拆解记录，请重新拆解',
  RUN_QUERY_MISMATCH: '本次流程与困惑不匹配，请重新开始拆解',
  MODERATION_UNAVAILABLE: '内容安全检测暂时不可用，请稍后重试',
  FORBIDDEN: '只能操作自己的内容',
  ALREADY_PUBLISHED: '这条路径已经公开过了',
  POST_NOT_FOUND: '这张卡片不存在或已被撤回',
  ALREADY_DELETED: '这张卡片已经撤回过了',
  ALREADY_REGISTERED: '当前身份已经注册过',
  BAD_USERNAME: '用户名需要 3-32 位',
  BAD_PASSWORD: '密码至少需要 8 位',
  USERNAME_TAKEN: '这个用户名已被占用，换一个试试',
  MODERATION_REJECTED: '内容含有敏感词，请换个说法再试',
  EMPTY_TRY_ITEMS: '暂时没有可用的示例困惑，请稍后再试',
  PLAZA_LIKE_FAILED: '点赞失败，请稍后重试',
  PLAZA_PUBLISH_FAILED: '公开失败，请稍后重试',
  PLAZA_DELETE_FAILED: '撤回失败，请稍后重试',
  PLAZA_REPORT_FAILED: '举报提交失败，请稍后重试',
  PLAZA_DETAIL_FAILED: '卡片加载失败，请稍后重试',
  REGISTER_FAILED: '注册失败，请稍后重试',
  LOGIN_FAILED: '用户名或密码不正确',
  LOGIN_REQUIRED_FIELDS: '请输入用户名和密码',
  LOGIN_TOO_MANY_ATTEMPTS: '尝试次数过多，请稍后再试',
  LOGOUT_FAILED: '退出登录失败，请稍后重试',
  ACCOUNT_NOT_BOUND: '账号数据异常，请联系管理员'
};
function errText(e) {
  const raw = String(e && e.message || e || '').trim();
  if (!raw) return '操作失败，请稍后重试';
  // 后端 message 已是中文人话时直接沿用，不二次加工。
  if (/[\u4e00-\u9fa5]/.test(raw)) return raw;
  const upper = raw.toUpperCase();
  for (const code of Object.keys(ERR_MESSAGES)) {
    if (upper.includes(code)) return ERR_MESSAGES[code];
  }
  if (upper.includes('FETCH') || upper.includes('NETWORK') || upper.includes('ECONNREFUSED')) {
    return '无法连接服务，后端可能尚未启动';
  }
  if (upper.includes('TIMEOUT')) return '请求超时，请稍后重试';
  if (upper.includes('429')) return '请求太频繁或今日额度已用完，请稍后再试';
  return '操作失败，请稍后重试';
}
function safeSummary(s) {
  return String(s || '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/&lt;em&gt;/g, '<em>').replace(/&lt;\/em&gt;/g, '</em>');
}
// 短摘要：纯展示层折叠，不新增任何 API 调用、不消耗额度
const BRIEF_LEN = 150;
function briefOf(s, n) {
  const plain = String(s || '').replace(/<[^>]+>/g, '');
  n = n || BRIEF_LEN;
  if (plain.length <= n) return { text: plain, clipped: false };
  let cut = plain.slice(0, n);
  const stops = ['。', '！', '？', '；', '\n'];
  let last = -1;
  stops.forEach(ch => { last = Math.max(last, cut.lastIndexOf(ch)); });
  if (last > n * 0.5) cut = cut.slice(0, last + 1);
  return { text: cut, clipped: true };
}
function sourceLinks(ids) {
  if (!ids || !ids.length) return '';
  return ids.map(id => {
    const e = state.excerpts.find(x => x.id === Number(id));
    if (!e) return '';
    if (e.source === 'model') return '<span class="src-model">AI 要点 #' + e.id + '</span>';
    if (!e.url) return '';
    const url = esc(e.url);
    // 结果页来源：@作者右侧附「阅读原文」，两处都可点开知乎原回答
    return '<span class="src-person">' +
      '<a href="' + url + '" target="_blank" rel="noopener">@' + esc(e.author) + '</a>' +
      '<a class="read-origin" href="' + url + '" target="_blank" rel="noopener" ' +
      'title="在知乎阅读原文">阅读原文 ↗</a>' +
      '</span>';
  }).filter(Boolean).join('');
}

// ---------- v3.0：视图 / 步骤条 / 弹窗 ----------
// v0.6：四个视图 + 三模块 tab。coach 模块含 home/result 两视图（拆解流程内切换）。
const VIEW_IDS = { home: 'viewHome', result: 'viewResult', plaza: 'viewPlaza', me: 'viewMe' };
function switchView(name) {
  state.view = name;
  Object.values(VIEW_IDS).forEach(id => {
    const v = $(id); if (v) { v.classList.add('hidden'); v.classList.remove('view-in'); }
  });
  const target = $(VIEW_IDS[name] || 'viewHome');
  target.classList.remove('hidden');
  void target.offsetWidth;              // 强制 reflow 以重播入场动画
  target.classList.add('view-in');
  // 步骤条只属于「拆解困惑」流程，其他模块隐藏
  const stepper = $('stepper');
  if (stepper) stepper.classList.toggle('hidden', !(name === 'home' || name === 'result'));
  // 三模块 tab 高亮：home/result → coach
  const activeModule = (name === 'plaza' || name === 'me') ? name : 'coach';
  document.querySelectorAll('.module-tab').forEach(t =>
    t.classList.toggle('active', t.dataset.module === activeModule));
  // v0.9.1：手机端液态玻璃底栏的水滴指示器滑到选中项（桌面端该元素隐藏）
  const drop = $('navDrop');
  if (drop) {
    const order = ['coach', 'plaza', 'me'];
    drop.style.setProperty('--drop-i', String(Math.max(0, order.indexOf(activeModule))));
  }
  window.scrollTo({ top: 0, behavior: 'smooth' });
}
// 模块切换：拆解流程中途切走时先取消，再加载目标模块数据
function switchModule(module) {
  if (state.phase !== 'none') cancelFlow('切换模块，取消本次拆解');
  if (module === 'coach') {
    // v0.9.8：本轮已成功生成路径（结果页 DOM 仍在、弹窗已关）时，切去广场/我
    // 再切回来应恢复结果页，而不是无条件回首页把结果顶掉。
    // 只有「换一个困惑」/ 新开一轮会经 cancelFlow 清空 state.result。
    if (state.resultShown && state.result && state.phase === 'none') { switchView('result'); setStep(4); }
    else { switchView('home'); setStep(1); }
    refreshQuota();
  }
  else if (module === 'plaza') { switchView('plaza'); loadPlaza(); }
  else if (module === 'me') { switchView('me'); loadMe(); }
}
function setStep(n) {
  document.querySelectorAll('.stepper-item').forEach(el => {
    const s = Number(el.dataset.step);
    el.classList.toggle('active', s === n);
    el.classList.toggle('done', s < n);
  });
}
// 阶段切换：
//   经历只在 excerpts 阶段出现；进入 bubbles/path 后整块隐藏。
//   用户明确反馈：分岔区再显示第一轮真人经历会很乱，而且挤压泡泡框；
//   因此不再保留「限高可滚动」的 compact 形态，泡泡区独占弹窗高度且不再逐环变小。
function setPhase(phase) {
  state.phase = phase;
  const ex = $('phaseExcerpts'), bub = $('phaseBubbles'), pth = $('phasePath');
  ex.classList.toggle('hidden', phase === 'bubbles' || phase === 'path');
  ex.classList.remove('compact');
  bub.classList.toggle('hidden', phase !== 'bubbles');
  pth.classList.toggle('hidden', phase !== 'path');
  $('modal').classList.toggle('path-slim', phase === 'path');
  // 入场动画只给「当前激活的下方阶段」，且切走时把经历区的 phase-in 移除，
  // 避免任何一次容器重播造成「经历又闪一下」的错觉。
  if (phase !== 'excerpts') ex.classList.remove('phase-in');
  const active = phase === 'excerpts' ? ex : (phase === 'bubbles' ? bub : pth);
  active.classList.remove('phase-in');
  void active.offsetWidth;
  active.classList.add('phase-in');
}
function openModal(phase) {
  show('overlay');
  $('modal').classList.remove('shrink', 'grow');
  setPhase(phase);
  document.body.style.overflow = 'hidden';
}
function closeModal() {
  hide('overlay');
  state.phase = 'none';
  document.body.style.overflow = '';
  $('modal').classList.remove('shrink', 'grow', 'path-slim');
  $('phaseExcerpts').classList.remove('compact', 'hidden', 'phase-in');
  $('phaseBubbles').classList.add('hidden');
  $('phasePath').classList.add('hidden');
}
// 弹窗缩小 → 切换阶段 → 回到正常尺寸（对应「弹窗缩小后进入泡泡选择阶段」）
function shrinkModal(cb) {
  const m = $('modal');
  m.classList.remove('grow');
  m.classList.add('shrink');
  setTimeout(() => {
    cb();
    m.classList.remove('shrink');
    m.classList.add('grow');
    setTimeout(() => m.classList.remove('grow'), 320);
  }, 300);
}
function cancelFlow(reason) {
  runId++;  // 作废所有仍在飞行的旧请求与旧定时器（双条件门会被 isStale 拦下）
  if (state.phase !== 'none') closeModal();
  loading(false);
  setStartBusy(false);
  state.tree = null; state.currentNode = null; state.trail = [];
  state.result = null; state.resultShown = false; state.backClicks = 0;
  state.intent = null; state.excerpts = []; state.runKey = '';
  state.excerptSource = 'zhihu';
  state.fadeDone = false; state.pipelineDone = false;
  state.transitioning = false; state.bubbleLocked = false; state.pathPending = false;
  state.bubbleSeen = false;
  switchView('home');
  setStep(1);
  log('info', reason + '：已取消本次流程，等待新的困惑');
}

// ---------- 初始化 / 额度即时显示 ----------
// 额度在三个时机刷新：①页面初始化 ②切回「拆解困惑」 ③每次 /api/excerpts 闸门返回快照。
// 之前只在初始化拉一次，扣完额度后首页一直显示旧数字，用户反馈「显示不及时」。
let quotaLimits = { session: 2, global: 10 };
function paintQuotaNote(session, global) {
  const el = $('quotaNote');
  if (!el || !session || !global) return;
  const sl = session.limit != null ? session.limit : quotaLimits.session;
  const gl = global.limit != null ? global.limit : quotaLimits.global;
  quotaLimits = { session: sl, global: gl };
  el.textContent = '今日可用：你 ' + session.remaining + '/' + sl +
    ' 次 · 全站剩余 ' + global.remaining + '/' + gl + ' 次（每天 0 点重置）';
}
function applyGateQuota(gate) {
  // /api/excerpts 的闸门快照字段与 /api/quota 不同，统一在这里转换后立即上屏。
  if (!gate || gate.remainingSession == null || gate.remainingGlobal == null) return;
  paintQuotaNote({ remaining: gate.remainingSession, limit: quotaLimits.session },
                 { remaining: gate.remainingGlobal, limit: quotaLimits.global });
}
async function refreshQuota() {
  // 首次访问先拿匿名身份 Cookie，再读今日剩余次数；切模块回来也会重新读。
  try {
    await API.session();
    const q = await API.quota();
    if (q.visitor && q.visitor.id != null) myVisitorId = q.visitor.id;
    const s = q.quota && q.quota.session, g = q.quota && q.quota.global;
    if (s && g) paintQuotaNote(s, g);
    await refreshMyPosts();
  } catch (e) { /* quota 只读失败不影响主流程 */ }
}

// ==========================================================================
// 模块「困惑广场」
// 严格按后端返回结构渲染：list = {posts:[{id,query,title,overview,author,steps,reports,createdAt}]}
// detail = {post:{id,query,title,overview,author,result,trail,evidenceLinks,createdAt}}
// 卡片只展示摘要 / 路径 / 原文链接，不含摘录全文；失败只提示，不造假数据。
// ==========================================================================
let plazaPosts = [];           // 当前列表缓存
let plazaSort = 'new';         // new | likes（按时间 / 按赞数）
let likingPosts = new Set();   // 正在请求中的卡片，防止重复点赞 / 重复取消
let myVisitorId = null;        // /api/quota 下发的匿名身份 id
let currentPlazaId = null;     // 详情弹层当前卡片 id

// 归属判断：后端广场接口不回显 owner id（统一「匿名」），前端只认本浏览器会话里
// 由 publish 真实返回的卡片 id。会话内持久化，刷新不丢；清浏览数据即失效——与匿名身份口径一致。
const MY_POSTS_KEY = 'fyp_my_plaza_posts';
let serverPostIds = [];   // 由 /api/plaza/mine 下发，已登录时跨浏览器恢复
let serverPosts = [];     // 「我」模块直接用的卡片列表
function myPostIds() {
  let local = [];
  try { local = JSON.parse(sessionStorage.getItem(MY_POSTS_KEY) || '[]').map(Number); }
  catch (e) { local = []; }
  return Array.from(new Set(local.concat(serverPostIds).map(Number).filter(Number.isFinite)));
}
function rememberMyPost(id) {
  if (id == null) return;
  const ids = myPostIds();
  if (!ids.includes(Number(id))) { ids.push(Number(id)); sessionStorage.setItem(MY_POSTS_KEY, JSON.stringify(ids)); }
}
function isMyPost(id) { return myPostIds().includes(Number(id)); }
async function refreshMyPosts() {
  try {
    const d = await API.plazaMine();
    const posts = Array.isArray(d.posts) ? d.posts : [];
    serverPosts = posts;
    serverPostIds = posts.map(p => Number(p.id)).filter(Number.isFinite);
  } catch (e) {
    serverPosts = [];
    serverPostIds = [];
  }
}

function fmtDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return String(iso).slice(0, 10);
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') +
    '-' + String(d.getDate()).padStart(2, '0');
}

function likeButtonHtml(p, cls) {
  const liked = !!p.liked;
  return '<button type="button" class="' + cls + (liked ? ' liked' : '') +
    '" data-like="' + esc(p.id) + '" aria-pressed="' + liked + '">' +
    (liked ? '已赞' : '点赞') + ' <b>' + Number(p.likeCount || 0) + '</b></button>';
}
function paintSortButtons() {
  document.querySelectorAll('#plazaSorts .sort-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.sort === plazaSort));
}
function applyLikeToUI(id, d) {
  const pid = Number(id);
  const post = plazaPosts.find(p => Number(p.id) === pid);
  if (post) { post.likeCount = d.likeCount; post.liked = d.liked; }
  document.querySelectorAll('[data-like="' + pid + '"]').forEach(btn => {
    btn.classList.toggle('liked', !!d.liked);
    btn.setAttribute('aria-pressed', String(!!d.liked));
    btn.innerHTML = (d.liked ? '已赞' : '点赞') + ' <b>' + Number(d.likeCount || 0) + '</b>';
  });
}
async function togglePlazaLike(id, btn) {
  const pid = Number(id);
  if (likingPosts.has(pid)) return;          // 请求未完成前忽略连点，绝不重复点赞
  likingPosts.add(pid);
  if (btn) btn.disabled = true;
  try {
    const d = await API.plazaLike(pid);
    applyLikeToUI(pid, d);
    toast(d.liked ? '已点赞' : '已取消点赞');
    // 按赞数排序时，点赞后顺序会变，重新拉一次列表保持顺序正确。
    if (plazaSort === 'likes' && state.view === 'plaza') loadPlaza();
  } catch (e) {
    toast('点赞失败：' + errText(e), 3200);
  } finally {
    likingPosts.delete(pid);
    if (btn && document.contains(btn)) btn.disabled = false;
  }
}

async function loadPlaza() {
  const list = $('plazaList'), hint = $('plazaHint');
  list.innerHTML = '<div class="module-empty">正在加载公开卡片…</div>';
  try {
    const d = await API.plazaList(plazaSort);
    plazaPosts = Array.isArray(d.posts) ? d.posts : [];
    plazaSort = d.sort === 'likes' ? 'likes' : 'new';
    paintSortButtons();
    hint.textContent = '共 ' + plazaPosts.length + ' 条公开路径 · 全部匿名 · ' +
      (plazaSort === 'likes' ? '按赞数排列' : '按时间排列');
    const badge = $('plazaTabBadge');
    if (badge) { badge.textContent = String(plazaPosts.length); badge.classList.remove('hidden'); }
    if (!plazaPosts.length) {
      list.innerHTML = '<div class="module-empty">还没有人公开路径。你可以在「拆解困惑」生成结果后，点「公开到广场」成为第一条。</div>';
      return;
    }
    // --i 让卡片依次展开，排序切换时也会重播这段动效
    list.innerHTML = plazaPosts.map((p, idx) => {
      const mine = isMyPost(p.id);
      return '<article class="plaza-card" style="--i:' + idx + '" data-id="' + esc(p.id) + '">' +
        '<div class="pc-top"><span class="pc-tag' + (mine ? ' mine' : '') + '">' +
          (mine ? '我公开的' : '匿名') + '</span>' +
          '<span>' + esc(fmtDate(p.createdAt)) + '</span>' +
          (p.reports ? '<span>· ' + Number(p.reports) + ' 次举报</span>' : '') + '</div>' +
        '<div class="pc-title">' + esc(p.title || '未命名路径') + '</div>' +
        '<div class="pc-query">困惑：' + esc(p.query || '') + '</div>' +
        '<div class="pc-overview">' + esc(p.overview || '') + '</div>' +
        '<div class="pc-foot"><span><b>' + Number(p.steps || 0) + '</b> 个路径模块</span>' +
          likeButtonHtml(p, 'pc-like') +
          '<span class="pc-open">查看详情 →</span></div></article>';
    }).join('');
  } catch (e) {
    list.innerHTML = '<div class="module-empty err">加载失败：' + esc(errText(e)) + '</div>';
    hint.textContent = '加载失败';
  }
}

function openPlazaDetail() {
  $('plazaOverlay').classList.remove('hidden');
  document.body.style.overflow = 'hidden';
}
function closePlazaDetail() {
  $('plazaOverlay').classList.add('hidden');
  document.body.style.overflow = '';
  currentPlazaId = null;
}
async function showPlazaDetail(id) {
  currentPlazaId = id;
  $('plazaDetailTitle').textContent = '路径详情';
  $('plazaDetailBody').innerHTML = '<div class="module-empty">正在加载…</div>';
  openPlazaDetail();
  try {
    const d = await API.plazaDetail(id);
    const p = d.post || {};
    const r = p.result || {};
    const steps = Array.isArray(r.steps) ? r.steps : [];
    const trail = Array.isArray(p.trail) ? p.trail : [];
    const links = Array.isArray(p.evidenceLinks) ? p.evidenceLinks : [];
    const mine = isMyPost(id);
    let html = '<div class="pd-query"><b>困惑：</b>' + esc(p.query || '') + '</div>';
    html += '<div class="pd-section"><h4>路径 · ' + steps.length + ' 个模块</h4>';
    html += steps.length ? steps.map((s, i) =>
      '<div class="pd-step"><span class="sn">' + (i + 1) + '</span><div>' +
      '<div class="sl">' + esc(s.label || '') + '</div>' +
      (s.detail ? '<div class="sd">' + esc(s.detail) + '</div>' : '') + '</div></div>').join('')
      : '<div class="module-empty">该卡片未保存路径模块</div>';
    if (r.conclusion && r.conclusion.label) {
      html += '<div class="pd-step"><span class="sn">✓</span><div><div class="sl">' +
        esc(r.conclusion.label) + '</div>' + (r.conclusion.detail ? '<div class="sd">' +
        esc(r.conclusion.detail) + '</div>' : '') + '</div></div>';
    }
    html += '</div>';
    if (trail.length) {
      html += '<div class="pd-section"><h4>走过的分岔</h4><div class="pd-trail">' +
        trail.map(t => {
          // v0.9.6：自定义项优先展示用户真正填写的原文，而不是 label「＋自定义」。
          // 旧卡片当时没有上传 customText，回退显示 label（历史数据无法回填）。
          const custom = String((t && t.customText) || '').trim();
          const showCustom = !!(t && t.isCustom && custom);
          const answer = showCustom ? custom : String((t && t.label) || '');
          return '<div class="pd-trail-row">第 ' + esc(t && t.depth) + ' 环 · ' +
            esc(t && t.question) + ' → <b>' + esc(answer) + '</b>' +
            (showCustom ? '<span class="pd-custom-tag">自定义</span>' : '') + '</div>';
        }).join('') + '</div></div>';
    }
    html += '<div class="pd-section"><h4>参考原文（仅标题 / 署名 / 链接）</h4><div class="pd-links">' +
      (links.length ? links.map(l => '<div class="pd-link"><span class="src">' +
        esc(l.author || l.source || '来源') + '</span>' +
        (l.url ? '<a href="' + esc(l.url) + '" target="_blank" rel="noopener">' +
          esc(l.title || l.url) + ' ↗</a>' : '<span>' + esc(l.title || '') + '</span>') +
        '</div>').join('') : '<div class="module-empty">无原文链接</div>') + '</div></div>';
    html += '<div class="pd-actions">' + likeButtonHtml(p, 'btn ghost sm pd-like') +
      (mine ? '<button class="btn ghost sm" id="pdDeleteBtn">撤回这条</button>' : '') +
      '<button class="btn ghost sm" id="pdReportBtn">举报</button></div>';
    html += '<form class="pd-report-form hidden" id="pdReportForm">' +
      '<input id="pdReportReason" type="text" maxlength="120" placeholder="举报理由（选填，最多 120 字）">' +
      '<button class="btn primary sm" type="submit">提交举报</button></form>';
    html += '<p class="pd-note">卡片由匿名用户公开，仅作同处境参考；内容由 AI 生成，不构成个人决策建议。不会展示摘录全文。</p>';
    $('plazaDetailBody').innerHTML = html;
    const pdLike = $('plazaDetailBody').querySelector('.pd-like');
    if (pdLike) pdLike.addEventListener('click', () => togglePlazaLike(id, pdLike));
    if (mine) $('pdDeleteBtn').addEventListener('click', () => doPlazaDelete(id));
    $('pdReportBtn').addEventListener('click', () => $('pdReportForm').classList.toggle('hidden'));
    $('pdReportForm').addEventListener('submit', async ev => {
      ev.preventDefault();
      try {
        await API.plazaReport({ id, reason: $('pdReportReason').value.trim() });
        toast('举报已提交，感谢反馈'); $('pdReportForm').classList.add('hidden');
      } catch (e) { toast('举报失败：' + errText(e), 3500); }
    });
  } catch (e) {
    $('plazaDetailBody').innerHTML = '<div class="module-empty err">加载失败：' + esc(errText(e)) + '</div>';
  }
}
async function doPlazaDelete(id) {
  if (!window.confirm('确定撤回这条公开路径吗？撤回后不可恢复。')) return;
  try {
    await API.plazaDelete(id);
    const ids = myPostIds().filter(x => x !== Number(id));
    sessionStorage.setItem(MY_POSTS_KEY, JSON.stringify(ids));
    serverPostIds = serverPostIds.filter(x => x !== Number(id));
    serverPosts = serverPosts.filter(p => Number(p.id) !== Number(id));
    toast('已撤回'); closePlazaDetail();
    if (state.view === 'plaza') loadPlaza();
    if (state.view === 'me') loadMe();
  } catch (e) { toast('撤回失败：' + errText(e), 3500); }
}

// 结果页：公开到广场（后端按 runId 找本次流程，不重新检索、不扣额度）
async function publishResult() {
  if (!state.result || !runId) { toast('没有可公开的拆解结果'); return; }
  const btn = $('publishBtn');
  if (btn) { btn.disabled = true; btn.textContent = '公开中…'; }
  try {
    // 后端 publish 从 body 取 excerpts / trail；trail 需含 depth/question/label/isCustom
    // v0.9.6：自定义填写的原文必须一起传。否则后端只拿到 label「＋自定义」，
    // 广场详情就只会显示这个占位标签，而不是用户真正写下的处境。
    const trail = buildAnswers().answered.map(a => ({
      depth: a.depth, question: a.questionId, label: a.label,
      isCustom: !!a.isCustom, customText: a.customText || ''
    }));
    // v0.9.7：公开前再兜一次本地预检。历史流程 / 绕过输入浮窗的数据也拦在
    // 前端，避免「走完整个流程 → 点公开 → 才被拒」这种改不回去的卡住。
    const bad = trail.find(a => a.isCustom && customGuard(a.customText, true));
    if (bad) {
      toast('你写下的自定义内容不适合公开，请重新拆解并换个说法', 4200);
      return;   // finally 会恢复按钮，不会产生禁用态残留
    }
    const d = await API.plazaPublish({
      runId: String(runId), runKey: state.runKey, excerpts: state.excerpts, trail
    });
    if (d.post && d.post.id) rememberMyPost(d.post.id);
    toast(d.created ? '已公开到广场' : (d.message || '这条路已有人公开，已为你跳转'));
    log('ok', d.created ? '路径已公开到困惑广场' : '相同困惑已存在，跳到已有卡片');
    switchModule('plaza');
    if (!d.created && d.post && d.post.id) showPlazaDetail(d.post.id);
  } catch (e) {
    const msg = errText(e);
    // 后端词库比前端预检更严时仍可能拒绝：给明确、诚实的出路，
    // 不静默失败、不把用户留在「点不动也改不了」的状态。
    const blocked = /MODERATION_REJECTED/i.test(String((e && e.message) || ''));
    toast('公开失败：' + msg +
      (blocked ? '。请重新拆解并改写那一环的自定义内容后再公开' : ''), 4200);
    log('err', '公开到广场失败：' + msg);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '公开到广场'; }
  }
}

// ==========================================================================
// 模块「我」：身份 / 额度 / 注册 / 我公开过的卡片
// ==========================================================================
function fieldRow(k, v, cls) {
  return '<div class="me-field"><span class="k">' + esc(k) + '</span><span class="v ' +
    (cls || '') + '">' + esc(v == null ? '—' : v) + '</span></div>';
}
function setAuthMode(mode) {
  const login = $('loginForm'), register = $('registerForm');
  if (!login || !register) return;
  const isLogin = mode !== 'register';
  login.classList.toggle('hidden', !isLogin);
  register.classList.toggle('hidden', isLogin);
  document.querySelectorAll('#authSwitch [data-auth]').forEach(b => {
    b.classList.toggle('active', b.dataset.auth === (isLogin ? 'login' : 'register'));
  });
}

async function loadMe() {
  let account = { authenticated: false }, q = {}, mine = { posts: [] };
  try {
    [account, q, mine] = await Promise.all([
      API.account(), API.quota(), API.plazaMine()
    ]);
  } catch (e) {
    $('meIdentity').innerHTML = '<div class="module-empty err">身份加载失败：' + esc(errText(e)) + '</div>';
    $('meQuota').innerHTML = '<div class="module-empty err">额度加载失败：' + esc(errText(e)) + '</div>';
    $('mePosts').innerHTML = '<div class="module-empty err">历史加载失败：' + esc(errText(e)) + '</div>';
    return;
  }
  const v = q.visitor || account.visitor || {};
  const loggedIn = !!account.authenticated;
  myVisitorId = v.id != null ? v.id : null;
  const posts = Array.isArray(mine.posts) ? mine.posts : [];
  serverPosts = posts;
  serverPostIds = posts.map(p => Number(p.id)).filter(Number.isFinite);

  $('meIdentity').innerHTML =
    fieldRow('身份编号', v.id != null ? '#' + v.id : '—') +
    fieldRow('状态', loggedIn ? '已登录账号' : (v.registered ? '已注册，请登录恢复' : '匿名用户'),
             loggedIn ? 'ok' : 'warn') +
    fieldRow('来源网络', v.ipMasked || '—') +
    fieldRow('创建时间', fmtDate(v.createdAt));
  const s = (q.quota && q.quota.session) || {}, g = (q.quota && q.quota.global) || {};
  $('meQuota').innerHTML =
    fieldRow('你今日剩余', (s.remaining != null ? s.remaining : '—') + ' / ' + (s.limit != null ? s.limit : '—')) +
    fieldRow('全站今日剩余', (g.remaining != null ? g.remaining : '—') + ' / ' + (g.limit != null ? g.limit : '—')) +
    fieldRow('重置时间', '每天 0 点 · Asia/Shanghai');

  const box = $('meRegisterBox'), regged = $('meRegistered'), hint = $('registerHint');
  if (loggedIn) {
    box.classList.add('hidden'); regged.classList.remove('hidden');
    regged.innerHTML =
      fieldRow('当前账号', account.username || '已登录', 'ok') +
      fieldRow('恢复的身份', v.id != null ? '#' + v.id : '—') +
      '<button class="btn ghost account-logout" type="button" id="logoutBtn">退出登录</button>';
    hint.textContent = '已恢复账号历史；登录前在本浏览器产生的匿名记录不会自动并入账号。';
  } else {
    box.classList.remove('hidden'); regged.classList.add('hidden');
    setAuthMode('login');
    hint.textContent = '注册后可在其他浏览器登录，恢复同一身份与历史；登录前的匿名记录不会自动并入账号。';
  }

  let shown = posts.slice();
  const ids = myPostIds();
  if (!shown.length && ids.length) {
    try {
      const d = await API.plazaList();
      shown = (Array.isArray(d.posts) ? d.posts : []).filter(p => ids.includes(Number(p.id)));
    } catch (e) { shown = []; }
  }
  const el = $('mePosts');
  if (!shown.length) {
    el.innerHTML = '<div class="module-empty">你还没有公开过路径。生成结果后点「公开到广场」即可。</div>';
  } else {
    el.innerHTML = '<div class="me-posts-inline">' + shown.map(p =>
      '<div class="me-field"><span class="k">' + esc(fmtDate(p.createdAt)) + ' · ' +
      Number(p.steps || 0) + ' 模块</span><span class="v"><a href="javascript:void(0)" class="me-post-link" data-id="' +
      esc(p.id) + '">' + esc(p.title || p.query || '未命名路径') + ' ↗</a></span></div>').join('') + '</div>';
    el.querySelectorAll('.me-post-link').forEach(a =>
      a.addEventListener('click', () => showPlazaDetail(a.dataset.id)));
  }
}

// 原生 select 在内嵌预览容器里弹出会漂到左上角：改为 fixed 定位的自定义列表。
// 隐藏的 select 仍作为状态源，所有既有读取 .value / .selectedOptions 的代码不用改。
function enhanceSelects() {
  ['timeFilter', 'authorFilter'].forEach(id => {
    const sel = $(id), btn = $(id + 'Btn'), popup = $(id + 'Popup');
    if (!sel || !btn || !popup) return;
    document.body.appendChild(popup); // 脱离任何 transform/filter 祖先
    const selectedText = () => sel.selectedOptions[0] ? sel.selectedOptions[0].text : '';
    const close = () => { popup.classList.add('hidden'); btn.classList.remove('open'); };
    const render = () => {
      popup.innerHTML = Array.from(sel.options).map(o =>
        '<div class="select-option" role="option" data-value="' + esc(o.value) +
        '" aria-selected="' + (o.value === sel.value ? 'true' : 'false') + '">' +
        esc(o.text) + '</div>').join('');
      btn.textContent = selectedText();
    };
    const open = () => {
      document.querySelectorAll('.select-popup').forEach(p => p.classList.add('hidden'));
      document.querySelectorAll('.select-trigger').forEach(b => b.classList.remove('open'));
      render();
      const r = btn.getBoundingClientRect();
      popup.classList.remove('hidden');
      const w = popup.offsetWidth, h = popup.offsetHeight;
      popup.style.left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8)) + 'px';
      popup.style.top = (r.bottom + h + 12 > window.innerHeight ? Math.max(8, r.top - h - 6) : r.bottom + 6) + 'px';
      btn.classList.add('open');
    };
    btn.addEventListener('click', e => {
      e.stopPropagation();
      if (popup.classList.contains('hidden')) open(); else close();
    });
    popup.addEventListener('click', e => {
      const opt = e.target.closest && e.target.closest('.select-option');
      if (!opt) return;
      sel.value = opt.getAttribute('data-value');
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      // 之前只在 open() 里 render，选中后按钮文字仍是旧的，必须再开一次才更新。
      btn.textContent = opt.textContent.trim();
      render();
      close();
      // 若经历阶段正在展示，立即按新筛选重绘，而不是等下一次展开。
      if (state.excerpts.length && state.phase === 'excerpts') renderExcerpts(false);
    });
    render();
  });
  document.addEventListener('click', e => {
    if (!e.target.closest || (!e.target.closest('.select-wrap') && !e.target.closest('.select-popup'))) {
      document.querySelectorAll('.select-popup').forEach(p => p.classList.add('hidden'));
      document.querySelectorAll('.select-trigger').forEach(b => b.classList.remove('open'));
    }
  });
  window.addEventListener('resize', () => {
    document.querySelectorAll('.select-popup').forEach(p => p.classList.add('hidden'));
    document.querySelectorAll('.select-trigger').forEach(b => b.classList.remove('open'));
  });
}

// ---------- 「先试着」：示例困惑从数据库读取（人工在 admin 维护） ----------
// v0.7.6 起不再拉取知乎热榜 / 调用模型；空数据时隐藏示例区，不影响主流程。
function renderTryChips(items) {
  const clean = (Array.isArray(items) ? items : [])
    .filter(x => x != null && String(x).trim())
    .map(x => String(x).replace(/\s+/g, ' ').trim().slice(0, 60))
    .slice(0, 6);
  // 清掉上一次动态渲染的 chip（保留「先试着：」标签）
  document.querySelectorAll('#tryExamples .chip[data-q], #tryAgain .chip[data-q]')
    .forEach(n => n.remove());
  if (!clean.length) { hide('tryExamples'); hide('tryAgain'); return; }
  $('tryExamples').insertAdjacentHTML('beforeend', clean.map(q =>
    '<button class="chip" data-q="' + esc(q) + '">' +
      esc(q.length > 14 ? q.slice(0, 14) + '…' : q) + '</button>').join(''));
  $('tryAgain').insertAdjacentHTML('beforeend', clean.map(q =>
    '<button class="chip try-chip" data-q="' + esc(q) + '">' +
      esc(q.length > 10 ? q.slice(0, 10) + '…' : q) + '</button>').join(''));
  show('tryExamples'); show('tryAgain');
}

async function loadTryChips() {
  try {
    const d = await API.tryThis();
    if (d && d.ok && Array.isArray(d.items)) renderTryChips(d.items);
    else renderTryChips([]);
  } catch (e) {
    log('warn', '示例困惑读取失败：' + e.message);
    renderTryChips([]);
  }
}

async function init() {
  log('info', '知前带后 v3.4 · Django 版启动，正在检查运行环境…');
  enhanceSelects();
  refreshQuota();
  try {
    state.status = await API.status();
    if (!state.status.deepseek) throw new Error('DEEPSEEK_NOT_CONFIGURED');
    // v0.9.8：载入后端可维护的敏感词表，用于「点自定义 → 要过下一环」那一刻的即时预检。
    // /api/status 本就是启动必调的只读接口，这里不新增请求、不消耗任何额度。
    const remoteWords = state.status.customGuardWords;
    if (Array.isArray(remoteWords) && remoteWords.length) {
      GUARD_WORDS = Array.from(new Set(BUILTIN_GUARD_WORDS.concat(
        remoteWords.map(w => String(w || '').trim().toLowerCase()).filter(Boolean))));
    }
    state.categories = Array.isArray(state.status.categories) && state.status.categories.length
      ? state.status.categories : [];
    if (!state.categories.length) throw new Error('NO_CATEGORIES_FROM_SERVICE');
    log('ok', '意图分类体系已载入：' + state.categories.map(c => c.label).join(' / ') +
      '（每类 ' + (state.categories[0].clarifyAxes || []).length + ' 个澄清维度）');
    state.serviceReady = true;
    const zhihuOn = !!state.status.cli;
    const dot = $('statusDot');
    dot.className = zhihuOn ? 'dot ok' : 'dot warn';
    $('statusText').textContent = '服务就绪 · 知乎真人检索' + (zhihuOn ? '已连接' : '未连接（密钥未就绪）') +
      ' · DeepSeek ' + esc(state.status.model);
    log('ok', '服务就绪：v' + state.status.version + ' / 知乎 ' +
      (zhihuOn ? '✓ ' + esc(state.status.zhihuSecretMasked || '') : '✗ 密钥未就绪') +
      ' / DeepSeek ' + state.status.model + ' ✓');
    if (!zhihuOn) log('warn', '知乎密钥未就绪：开始拆解会收到明确错误，不会用 Mock 或预置资料代替');
    $('modeNote').innerHTML = '当前为 <b>实时模式</b>：每轮参考资料由 <b>知乎开放平台按你的困惑实时检索</b>（真人回答 + 原文链接），再做诊断与路径生成——换困惑不会拿到旧答案。' +
      '服务不可用时流程会直接停止，不使用任何预置资料。';
  } catch (e) {
    state.serviceReady = false;
    $('statusDot').className = 'dot warn';
    $('statusText').textContent = '服务不可用 · ' + esc(e.message);
    $('modeNote').innerHTML = '<b>无法连接后端服务，已停止加载</b>：不启用预置模式、不加载任何内置资料。请确认 Django 服务已启动后刷新页面。';
    const btn = $('startBtn');
    if (btn) { btn.disabled = true; btn.title = '服务不可用'; }
    log('err', '服务探测失败：' + e.message + '；已禁用「开始拆解」，不使用预置模式');
  }
  // 独立于服务探测：示例困惑纯读库，失败只隐藏示例区，不影响「开始拆解」
  loadTryChips();
}

// ---------- 作者近似分类与筛选 ----------
function classify(e) {
  const b = e.badgeText || '';
  if (/机构|官方|认证号|企业|公司/.test(b)) return 'org';
  if (/在校|学生|大学生|校园|新生/.test(b)) return 'student';
  if (String(e.authorityLevel) === '1' || String(e.authorityLevel) === '2') return 'student';
  return 'answerer';
}
function filteredExcerpts() {
  const now = Math.floor(Date.now() / 1000);
  const cut = { '1y': now - 365 * 86400, '3y': now - 3 * 365 * 86400, 'all': 0 }[$('timeFilter').value];
  const author = $('authorFilter').value;
  return state.excerpts.filter(e => {
    if (author !== 'all' && classify(e) !== author) return false;
    if (e.editTime && e.editTime < cut) return false;
    return true;
  });
}

function treeDepth(node) {
  if (!node) return 0;
  let m = 1;
  (node.options || []).forEach(o => { if (o.next) m = Math.max(m, 1 + treeDepth(o.next)); });
  return m;
}

// ---------- 步骤 1→2：输入、检索、诊断（弹窗内呈现经历） ----------
function skeletonHtml() {
  return Array.from({ length: 4 }, (_, i) =>
    '<div class="excerpt fade-item" style="--d:' + (i * 0.1).toFixed(2) + 's">' +
    '<div class="et">正在查阅同处境的经历…</div>' +
    '<div class="es">资料加载中，稍等一下</div></div>').join('');
}
// 服务不可用/接口失败时统一停止：作废在飞请求、关弹窗、禁用开始按钮，绝不加载预置资料。
function abortFlow(reason, myRun) {
  if (typeof myRun === 'number') runId = Math.max(runId, myRun + 1);
  closeModal();
  loading(false);
  const btn = $('startBtn');
  if (btn) { btn.disabled = true; btn.title = reason; }
  setStartBusy(false);
  state.tree = null; state.currentNode = null; state.trail = [];
  state.result = null; state.resultShown = false; state.backClicks = 0;
  state.intent = null; state.excerpts = []; state.runKey = '';
  state.fadeDone = false; state.pipelineDone = false;
  state.transitioning = false; state.bubbleLocked = false; state.pathPending = false;
  state.bubbleSeen = false;
  $('statusDot').className = 'dot warn';
  $('statusText').textContent = '流程已停止 · ' + reason;
  $('modeNote').innerHTML = '<b>' + esc(reason) + '</b>：已停止，不使用任何预置资料。请检查服务/额度后刷新页面。';
  log('err', reason + '；按你的要求停止，不使用预置模式');
  toast(reason + '，已停止', 5000);
}

async function start() {
  const q = $('queryInput').value.trim();
  if (!q) { toast('先写下你的困惑吧'); $('queryInput').focus(); return; }
  if (!state.serviceReady) {
    abortFlow('服务不可用（未通过环境检查）', runId);
    return;
  }

  const myRun = ++runId;
  state.query = q;
  state.trail = []; state.customText = ''; state.result = null; state.resultShown = false;
  state.intent = null; state.backClicks = 0;
  state.tree = null; state.currentNode = null; state.excerpts = []; state.runKey = '';
  state.treeDepth = MAX_DEPTH;
  state.directReady = false; state.bubbleLocked = false; state.bubbleSeen = false;
  state.pipelineDone = false; state.fadeDone = false; state.transitioning = false;
  state.pathPending = false;
  hide('toast');

  // 立即出现弹窗 + 背景模糊，弹窗内先给骨架，检索结果随后逐一淡入并保持可见
  $('excerptHint').textContent = '正在检索知乎上与你处境相似的回答…';
  $('excerpts').innerHTML = skeletonHtml();
  $('phaseHint').textContent = '正在检索并逐条呈现同处境的经历…';
  hide('sourceNotice');
  setStep(1);
  openModal('excerpts');
  setStep(2);
  setStartBusy(true);
  log('user', '用户输入困惑：' + q + '　[#' + myRun + ']');
  log('info', '搜索范围（说出困惑阶段已设定）：时间 ' + $('timeFilter').selectedOptions[0].text +
    ' · 作者 ' + $('authorFilter').selectedOptions[0].text);
  log('info', '打开背景模糊弹窗，进入「同处境经历」阶段；呈现完毕后自动进入下一步（无需点击）');

  // 资料链路：唯一来源 = 知乎开放平台按当前困惑实时检索（真人回答 + 原文链接）。
  // 任何失败都直接停止整条流程，不降级、不使用内置资料。
  state.excerptSource = 'zhihu';
  log('cli', '知乎站内检索：query="' + q + '" count=8　[#' + myRun + ']');
  loading(true, '正在检索知乎上同处境的真人回答…');
  try {
    const r = await API.excerpts(q, 8);
    if (isStale(myRun)) { log('info', '#' + myRun + ' 已被新流程取代，丢弃旧资料'); return; }
    applyGateQuota(r.quota);   // 闸门刚扣过 1 次，立刻更新首页额度，不等刷新
    state.runKey = r.runKey || r.runId || '';  // 后续 analyze/branch/path/publish 必须带它
    state.excerpts = r.excerpts || [];
    if (!state.excerpts.length) throw new Error('EMPTY_MATERIALS');
    state.excerptSource = r.source || 'zhihu';
    log('cli', '知乎返回 ' + state.excerpts.length + ' 条真人回答（含原文链接）：' +
      state.excerpts.slice(0, 4).map(e => '[' + e.id + ']@' + e.author).join(' ') + '　[#' + myRun + ']');
    logDebug('⓪', r.debug);
  } catch (e) {
    if (isStale(myRun)) return;
    if (/QUOTA/i.test(String(e && e.message || ''))) refreshQuota();
    abortFlow(errText(e), myRun);
    return;
  }
  if (isStale(myRun)) return;
  renderSourceNotice();
  renderExcerpts(true);       // 经历卡片逐一淡入
  scheduleFade(myRun, filteredExcerpts().length);

  // DeepSeek ①：意图分类 + 澄清维度 + 是否需要泡泡（失败即停止）
  loading(true, 'AI 正在判断你问的是哪一类问题…');
  log('req', '调用 DeepSeek ①「意图分类与问题诊断」');
  try {
    const r = await API.analyze(q, state.excerpts);
    if (isStale(myRun)) { log('info', '#' + myRun + ' 已被新流程取代，丢弃旧诊断结果'); return; }
    state.intent = r.analysis;
    logDebug('①', r.debug);
  } catch (e) {
    if (isStale(myRun)) return;
    abortFlow('意图分类失败：' + errText(e), myRun);
    return;
  }
  if (isStale(myRun)) return;

  const a = state.intent;
  const cat = a.intentCategory || { label: '未分类', id: 'unknown', whyMatched: '' };
  const axes = a.clarifyAxes || [];
  state.flow = a.needBubbles ? 'guided' : 'direct';
  log('decision', '★ 意图分类：' + cat.label + '（' + cat.id + '）｜' + (cat.whyMatched || ''));
  log('decision', '  类别说明：' + String(cat.description || '').replace(/\s+/g, ' ').slice(0, 120));
  if (axes.length) {
    log('decision', '  该类需澄清的维度（' + axes.length + ' 个）：' + axes.map(x => x.axis).join(' → '));
    log('decision', '  泡泡提示：' + String(a.bubbleHint || '').replace(/\s+/g, ' ').slice(0, 160));
  }
  log('decision', '判定：' + (a.needBubbles
    ? '需要泡泡澄清处境（4-6 环，每环 3 个气球）'
    : '问题已明确 → 跳过泡泡，直接生成结论式路径') + '｜' + a.decisionReason);
  log('decision', '概括分析：' + String(a.analysis || '').replace(/\s+/g, ' ').slice(0, 180));
  if (!a.needBubbles) {
    log('decision', '重点模块：' + (a.focusAreas || []).map(f => f.title).join(' → '));
    log('bubble', '泡泡选项：无（本次不向用户提问，弹窗呈现经历后直接进路径页）');
  }
  renderDecisionBanner();

  if (a.needBubbles) {
    // ①b：按「分类 + 澄清维度」生成泡泡树；接口失败即停止，不用本地兜底树。
    loading(true, 'AI 正在按「' + cat.label + '」生成 4-6 环泡泡…');
    log('req', '调用 DeepSeek ①b「分类驱动泡泡树」｜类别 ' + cat.id + '｜维度 ' + axes.length + ' 个');
    let tree = null;
    try {
      const r = await API.branch(q, state.excerpts, a);
      if (isStale(myRun)) { log('info', '#' + myRun + ' 已被新流程取代，丢弃旧泡泡树'); return; }
      tree = r.tree;
      logDebug('①b', r.debug);
      log(r.local ? 'warn' : 'bubble', r.local
        ? '服务端按本次「' + cat.label + '」的澄清维度动态构造了泡泡树（非静态预置）'
        : '泡泡树生成完成（4-6 环，每环 3 个气球）');
    } catch (e) {
      if (isStale(myRun)) return;
      abortFlow('泡泡树生成失败：' + errText(e), myRun);
      return;
    }
    if (isStale(myRun)) return;
    if (!tree) { abortFlow('泡泡树为空，已停止（不使用预置树）', myRun); return; }
    state.tree = tree;
    state.treeDepth = Math.max(1, treeDepth(tree));
    state.currentNode = tree;
    log('bubble', '泡泡树深度 ' + state.treeDepth + ' 环，每环最多 ' + MAX_BUBBLES + ' 个气球，每环均可自定义');
    logTreeOptions(tree);
  } else {
    log('info', '无需泡泡，直接生成结论式路径（结果页将逐一展开）');
    const directResult = await generateResult(myRun);
    if (isStale(myRun) || !directResult) return;   // 失败已由 abortFlow 停止
    state.directReady = true;
  }
  if (isStale(myRun)) return;
  loading(false);
  setStartBusy(false);
  state.pipelineDone = true;
  log('info', 'AI 管线就绪；与经历淡入双条件满足后自动进入下一环节');
  maybeAdvance(myRun);
}

// 双条件自动门：经历「全部淡入完毕」+「AI 管线就绪」后自动推进，全程无需点击。
// 谁慢等谁：淡入快而 AI 还在生成就等 AI；AI 快而淡入没结束就等淡入。
function maybeAdvance(myRun) {
  if (isStale(myRun) || state.phase !== 'excerpts' || state.transitioning) return;
  if (!state.fadeDone || !state.pipelineDone) return;
  log('ok', '经历已完整呈现并保持可见 + AI 管线就绪 → 自动进入下一环节');
  transitionFromExcerpts(myRun);
}
// 卡片「淡入后永久可见」由 styles.css 的 .fade-item{animation:fadeUp ... both} 保证。
// 这里只在最后一张卡片淡入结束的时刻置 fadeDone，触发上面的双条件自动门。
function scheduleFade(myRun, count) {
  const n = Math.max(1, count || 1);
  // 与 CSS 对齐：单卡 fadeUp .52s + 每张错峰 .11s ≈ 420 + n*110ms 时最后一张完成
  const fadeEnd = 420 + n * 110;
  $('phaseHint').textContent = '正在逐条呈现同处境的经历…';
  setTimeout(() => {
    if (isStale(myRun) || state.phase !== 'excerpts') return;
    state.fadeDone = true;
    $('phaseHint').textContent = state.pipelineDone
      ? '经历已完整呈现，正在自动进入下一步…'
      : '经历已完整呈现，AI 整理好就自动进入下一步…';
    log('info', '经历逐一淡入完成并保持可见（不会再逐一消失）');
    maybeAdvance(myRun);
  }, fadeEnd);
}
function transitionFromExcerpts(myRun) {
  if (isStale(myRun) || state.transitioning) return;
  state.transitioning = true;
  log('info', state.flow === 'direct'
    ? '经历呈现完毕，自动推进：问题已明确，跳过泡泡 → 弹窗内显示「正在显示路径」'
    : '经历呈现完毕，自动推进：弹窗缩小 → 进入泡泡选择阶段（经历完整保留在上方）');
  shrinkModal(() => {
    if (isStale(myRun)) return;
    if (state.flow === 'direct') {
      // 直出：结果已就绪，弹窗内先缩小显示过渡，再进结果页
      setPhase('path');
      $('pathTransitionSub').textContent = '问题已经明确，正在把结论式路径铺开…';
      setStep(4);
      state.transitioning = false;
      log('info', '弹窗已缩小，正在显示「正在显示路径」；此阶段不再展示文献');
      setTimeout(() => {
        if (isStale(myRun)) return;
        closeModal();
        presentResult('direct');
        log('ok', '进入结果页：路径模块逐一淡入');
      }, PATH_MIN_SHOW);
    } else {
      setPhase('bubbles');
      setStep(3);
      renderDecisionBanner();
      renderBubbles();
      state.transitioning = false;
      log('bubble', '泡泡阶段开始：问题在中央，3 个气球在周围浮动；经历完整保留在上方');
    }
  });
}

// 服务不可用时永久禁用；服务正常时 busy 只改文案（用户可随时改问题重提，新流程作废旧流程）
function setStartBusy(busy) {
  const btn = $('startBtn');
  if (!btn) return;
  btn.disabled = !state.serviceReady;
  const label = btn.querySelector('span');
  if (label) label.textContent = busy ? '重新拆解' : '开始拆解';
}

// ---------- 渲染：来源提醒 / 分类横幅 / 经历卡片 ----------
function renderDecisionBanner() {
  const a = state.intent;
  if (!a) return;
  const cat = a.intentCategory || { label: '未分类', id: 'unknown', whyMatched: '' };
  const axes = a.clarifyAxes || [];
  const el = $('decisionBanner');
  el.className = 'decision-banner' + (a.needBubbles ? ' guided' : '');
  const catChip = '<span class="cat-chip">意图分类 · ' + esc(cat.label) + '</span>';
  const axisLine = axes.length
    ? '<div class="decision-axes">澄清维度（' + axes.length + ' 环）：' + axes.map(x => esc(x.axis)).join(' → ') + '</div>'
    : '';
  el.innerHTML = a.needBubbles
    ? catChip + '<b>诊断：需要先澄清处境</b> —— ' + esc(a.decisionReason) +
      '。接下来按「' + esc(cat.label) + '」的关键维度用气球分岔。' + axisLine
    : catChip + '<b>诊断：问题已经明确</b> —— ' + esc(a.decisionReason) +
      '。不提供泡泡选项，直接基于参考资料生成结论式路径。';
}
function logTreeOptions(node) {
  if (!node) return;
  log('bubble', '泡泡根问题「' + node.question + '」｜选项：' +
    (node.options || []).map(o => o.label).join(' / '));
  const cat = (state.intent && state.intent.intentCategory) || {};
  log('bubble', '该泡泡按「' + (cat.label || '未分类') + '」生成，选项为该维度下的具体处境');
}
function renderSourceNotice() {
  const s = state.excerptSource;
  const html = s === 'model'
    ? '<b>⚠ 本次未使用知乎搜索</b>：以下资料由 <b>DeepSeek 按你当前困惑现生成</b>，' +
      '是 AI 参考要点，<b>不是真人分享、没有原文链接</b>。后续结论基于这些要点，请当作参考而非他人实证。'
    : '';
  ['sourceNotice', 'sourceNoticeResult'].forEach(id => {
    const el = $(id);
    if (!el) return;
    if (!html) { hide(id); return; }
    el.className = 'source-notice ' + (s === 'model' ? 'warn' : 'info');
    el.innerHTML = html;
    show(id);
  });
  if ($('excerptStepTitle')) {
    $('excerptStepTitle').innerHTML = '<span class="step-num">2</span> ' +
      (s === 'model' ? 'AI 按你的困惑生成的参考要点' : '找到同处境的真人经历');
  }
  if ($('siteFooter')) {
    $('siteFooter').textContent = s === 'model'
      ? '知前带后 · 黑客松 Demo ｜ 本次未使用知乎搜索，参考资料与结论由 DeepSeek 模型生成（非真人经历），不构成个人决策建议。'
      : '知前带后 · 黑客松 Demo ｜ 真人摘录来自知乎开放平台，路径与关怀为 AI 基于摘录生成，不构成个人决策建议。';
  }
}
function renderExcerpts(animate) {
  const list = filteredExcerpts();
  const src = state.excerptSource;
  $('excerptHint').textContent = (src === 'model'
    ? 'AI 按你的困惑生成 ' + list.length + ' 条参考要点（未使用知乎搜索，非真人经历）'
    : '找到 ' + list.length + ' 条与你处境相近的回答（来自知乎，可点开核对原文）') +
    ' · 默认显示摘要，可展开看完整摘录';
  $('excerpts').innerHTML = list.map((e, i) => {
    const isModel = e.source === 'model';
    const badge = e.badgeText ? ' · ' + esc(e.badgeText) : '';
    const meta = isModel
      ? '<span class="model-tag">AI 生成 · 非真人经历</span>' + badge + ' · 编号 ' + e.id
      : esc(e.author) + badge + ' · <span class="v">' + e.voteUp + ' 赞</span> · 编号 ' + e.id;
    const link = isModel
      ? '<span class="nolink">无原文链接（模型生成）</span>'
      : (e.url ? '<a href="' + esc(e.url) + '" target="_blank" rel="noopener">阅读原文 →</a>'
                : '<span class="nolink">暂无原文链接</span>');
    const brief = briefOf(e.summary);
    const body = brief.clipped
      ? '<div class="es-brief">' + safeSummary(brief.text) + '…</div>' +
        '<div class="es-full hidden">' + safeSummary(e.summary) + '</div>' +
        '<button type="button" class="es-toggle" data-exid="' + e.id + '">展开完整摘录 ↓</button>'
      : '<div class="es-full">' + safeSummary(e.summary) + '</div>';
    return '<div class="excerpt' + (isModel ? ' model' : '') + (animate ? ' fade-item' : '') +
      '" style="--d:' + (i * 0.11).toFixed(2) + 's" data-exid="' + e.id + '">' +
      '<div class="et">' + esc(e.title) + '</div>' +
      '<div class="em">' + meta + '</div>' +
      '<div class="es">' + body + '</div>' +
      '<div class="el">' + link + '</div>' +
      '</div>';
  }).join('') || '<p class="hint">当前筛选下没有匹配结果，试试放宽时间或作者条件。</p>';
}

// ---------- 步骤 3：中央问题 + 气球 ----------
function renderProgress() {
  const total = state.treeDepth || MAX_DEPTH;
  const cur = state.trail.length + 1;
  // 只保留固定数量的节点：旧实现把每一环已选答案都堆进来，越点越多、把泡泡框越挤越小。
  let html = '<span class="node cur">第 ' + Math.min(cur, total) + ' / ' + total + ' 环</span>';
  const last = state.trail[state.trail.length - 1];
  if (last) html += '<span class="node">已选：' + esc(String(last.option.label).slice(0, 10)) + '</span>';
  if (state.currentNode && cur < total) html += '<span class="node rest">可随时「就此结束」</span>';
  $('treeProgress').innerHTML = html;
}
function balloonHtml(o, i) {
  const custom = o.kind === 'custom';
  return '<button type="button" class="balloon b-pos-' + i + (custom ? ' is-custom' : '') +
    '" data-idx="' + i + '" style="--d:' + (i * 0.12).toFixed(2) +
    's;--rd:' + (i * 0.18).toFixed(2) + 's">' +
    '<span class="balloon-shine"></span>' +
    '<span class="balloon-inner">' +
    (custom ? '<span class="b-plus">＋</span>自己写' : esc(o.label)) +
    '</span></button>';
}
function renderBubbles() {
  renderProgress();
  const stage = $('bubbleStage');
  if (!state.currentNode) {
    stage.innerHTML = '<div class="arena-core"><span class="core-step">收集中</span>' +
      '<div class="core-q">正在整理你的选择…</div></div>';
    return;
  }
  const node = state.currentNode;
  const opts = (node.options || []).slice(0, MAX_BUBBLES);
  const depth = Math.min(state.trail.length + 1, state.treeDepth || MAX_DEPTH);
  // 用户要求：第一次泡泡缓缓从下方飘上来；第二轮起沿用原来的弹入动效。
  const firstRound = !state.bubbleSeen;
  state.bubbleSeen = true;
  stage.classList.toggle('first-round', firstRound);
  stage.classList.remove('custom-open');
  stage.innerHTML =
    '<div class="arena-core">' +
      '<span class="core-step">第 ' + depth + ' / ' + (state.treeDepth || MAX_DEPTH) + ' 环</span>' +
      '<div class="core-q">' + esc(node.question) + '</div>' +
      '<div class="core-why">为什么问这个 · ' + esc(node.rationale || '这是处境的关键分水岭') + '</div>' +
    '</div>' +
    '<div class="balloons">' + opts.map((o, i) => balloonHtml(o, i)).join('') + '</div>' +
    '<div class="custom-row hidden" id="customRow">' +
      '<span class="custom-tag">自己写</span>' +
      '<input id="customInput" maxlength="79" placeholder="写下你的情况（少于 80 字）" aria-label="写下你的情况，少于 80 字">' +
      '<button class="custom-submit" id="customOk" type="button" ' +
      'title="提交并继续下一环" aria-label="提交并继续下一环">' +
        '<span>下一步</span><span class="cs-arrow">→</span>' +
      '</button>' +
    '</div>';
  stage.querySelectorAll('.balloon').forEach(el =>
    el.addEventListener('click', () => onOption(Number(el.dataset.idx))));
  // v0.9.8：一轮内「← 上一步」点满 50 次后隐藏，重绘泡泡时也不能再把它显示回来。
  $('backBtn').classList.toggle('hidden',
    state.trail.length === 0 || state.backClicks >= MAX_BACK_CLICKS);
  $('stopBtn').classList.toggle('hidden', !(state.trail.length >= 2 && state.currentNode));
  state.bubbleLocked = false;
}
// ---------------------------------------------------------------------------
// v0.9.8：自定义文本即时预检 —— 真正的「敏感词库」判定（用户拍板口径）
// 上一版是前端自造的一堆导流正则，用户明确说「不是我想要的」。现在改为：
//   · 词库由后端 /api/status 下发（DB SensitiveWord + 文件词库，admin 可维护），
//     前端只做本地 contains 匹配，命中即「含敏感词」，不让过下一环；
//   · 广告导流词已收录进词库，不再靠前端硬编码规则猜；
//   · 只保留 2 条结构性规则（网址 / 手机号），因为词库无法枚举所有 URL 和数字；
//   · 少于 80 字、回车与按钮共用一个提交入口、拦截后保留输入与焦点，全部保留。
// 零网络、零额度、不卡住：status 本就是启动必调接口，提交那一刻纯本地匹配。
// 公开时 plaza_publish 仍用「同一次」check_text 做权威兜底，调用数不变。
// ---------------------------------------------------------------------------
const CUSTOM_MAX_LEN = 80;              // 「小于 80 字」→ 最多 79 字
// 兜底词：仅在 /api/status 未下发词库（旧服务 / 离线预览）时生效，
// 保证最明确的违规词依然拦得住；正常运行时以 GUARD_WORDS 为准。
const BUILTIN_GUARD_WORDS = [
  '__test_blocked_word__', '敏感词测试',
  '加我微信', '加微信', '代写', '代考', '包过', '刷单',
  '傻逼', '煞笔', '沙比', '赌博平台', '博彩'
].map(w => w.toLowerCase());
// 词库无法枚举的结构性特征：网址、独立手机号
const CUSTOM_STRUCT_PATTERNS = [
  /https?:\/\//i, /www\./i,
  /[\w-]+\.(?:com|cn|net|org|xyz|top|vip|cc|io|shop|me|link)\b/i,
  /\b1[3-9]\d{9}\b/
];
function customGuard(text, allowEmpty) {
  const t = String(text || '').trim();
  if (!t) return allowEmpty ? '' : '写下你的情况再继续';
  if (t.length >= CUSTOM_MAX_LEN) return '请少于 80 字，精简一下再继续';
  const lower = t.toLowerCase();
  const words = (GUARD_WORDS.length ? GUARD_WORDS : BUILTIN_GUARD_WORDS);
  for (const w of words) {
    if (w && lower.indexOf(w) !== -1) return '这段内容含有敏感词，请换个说法再继续';
  }
  for (const re of CUSTOM_STRUCT_PATTERNS) {
    if (re.test(t)) return '这段内容含有联系方式或网址，不适合公开，请换个说法';
  }
  return '';
}
function onOption(idx) {
  if (state.bubbleLocked || !state.currentNode) return;
  const opt = state.currentNode.options[idx];
  if (!opt) return;
  if (opt.kind === 'custom') {
    // 每一环都允许自定义：展开输入框，写完后仍继续走预生成子树
    const row = $('customRow'), stage = $('bubbleStage');
    row.classList.remove('hidden');
    stage.classList.add('custom-open');   // 底部泡泡轻轻上浮，给右下角浮窗让位
    const input = $('customInput');
    input.value = '';
    input.focus();
    log('bubble', '第 ' + (state.trail.length + 1) + ' 环：用户展开「＋自定义」输入');
    // 回车与按钮共用同一个提交函数，行为完全一致。
    // 任何拦截都必须给明确提示 + 保留输入 + 把焦点还回输入框：
    // 不隐藏浮窗、不移除 custom-open、不设 bubbleLocked，用户可直接改写重试，
    // 绝不会「点了没反应」被锁死在这一环。
    const submitCustom = () => {
      const text = input.value.trim();
      const problem = customGuard(text);
      if (problem) {
        toast(problem, 3400);
        input.focus();
        input.select();
        return;
      }
      row.classList.add('hidden');
      stage.classList.remove('custom-open');
      popAndAdvance(idx, text);
    };
    $('customOk').onclick = submitCustom;
    input.onkeydown = e => {
      if (e.key === 'Enter') { e.preventDefault(); submitCustom(); }
    };
    return;
  }
  popAndAdvance(idx, '');
}
function popAndAdvance(idx, customText) {
  if (state.bubbleLocked) return;
  state.bubbleLocked = true;
  const node = state.currentNode;
  const opt = node.options[idx];
  document.querySelectorAll('#bubbleStage .balloon').forEach(b =>
    b.classList.add(Number(b.dataset.idx) === idx ? 'popped' : 'vanish'));
  log('bubble', '第 ' + (state.trail.length + 1) + ' 环选择「' + opt.label + '」' +
    (customText ? '（自定义：' + customText + '）' : ''));
  setTimeout(() => {
    if (state.phase === 'bubbles') advance(node, opt, customText);
  }, 320);
}
function advance(node, opt, customText) {
  state.trail.push({ node, option: opt, customText });
  if (opt.next) {
    state.currentNode = opt.next;
    renderBubbles();
    logTreeOptions(opt.next);
  } else {
    log('bubble', '到达最后一环，开始生成路径');
    state.currentNode = null;
    finishPath();
  }
}
function goBack() {
  if (!state.trail.length || state.bubbleLocked) return;
  // v0.9.8：一轮最多 50 次。按钮点满后由 renderBubbles 隐藏，这里再兜一道，
  // 防止绕过 DOM 直接调用；同时给一次人话提示，不让按钮「无声消失」。
  if (state.backClicks >= MAX_BACK_CLICKS) {
    $('backBtn').classList.add('hidden');
    toast('本轮「上一步」已用完，可继续选泡泡或就此结束');
    return;
  }
  state.backClicks += 1;
  const last = state.trail.pop();
  state.currentNode = last.node;
  log('bubble', '回退一步（本轮第 ' + state.backClicks + '/' + MAX_BACK_CLICKS +
    ' 次），回到问题「' + last.node.question + '」');
  renderBubbles();
  if (state.backClicks >= MAX_BACK_CLICKS) {
    toast('本轮「上一步」已用完，接下来请选泡泡或就此结束');
  }
}
function stopNow() {
  if (state.trail.length < 2) { toast('至少回答两环才能生成路径'); return; }
  // v3.4：用户主动结束只是「不再继续」，不再把「终止于问题 qX」这种内部节点
  // 传给模型、也不在页面提示「你在 q1 后终止」。路径仍基于已回答的分岔生成。
  log('bubble', '用户提前结束，直接进入路径生成（已回答 ' + state.trail.length + ' 环）');
  finishPath();
}

// ---------- 步骤 4：路径 + 关怀 ----------
// v3.4：只把「已回答的分岔」交给模型，且用问题原文而非内部节点编号（q0/q1…）。
// 不再传 stoppedAt 与未答节点编号 —— 否则后端会把「终止于问题 q1 / 未回答的问题 q2…」
// 拼进 prompt，被模型复述成「你在 q1 后终止」这类用户明确不想要的提示。
function buildAnswers() {
  const answered = state.trail.map((t, i) => ({
    questionId: t.node.question || ('第 ' + (i + 1) + ' 环'),
    optionId: t.option.id,
    label: t.option.label,
    isCustom: t.option.kind === 'custom',
    customText: t.customText || '',
    depth: i + 1
  }));
  return { answered, unanswered: [], stoppedAt: null };
}
// v3.4：generateResult 不再接受/传递 stoppedAt。用户提前结束只是「已答若干环」，
// 与走到终点一样按已回答的分岔生成路径，页面与 prompt 都不出现「终止 / q1」字样。
async function generateResult(myRun) {
  if (typeof myRun !== 'number') myRun = runId;
  const flowAtCall = state.flow;
  const direct = flowAtCall === 'direct';
  loading(true, direct
    ? 'AI 正在基于摘录生成结论式路径…'
    : 'AI 正在综合你的选择，生成路径与关怀…');
  // 所有请求参数在当前时刻快照，后续不再读全局 state
  const queryAtCall = state.query;
  const excerptsAtCall = state.excerpts.slice();
  const intentAtCall = state.intent;
  const answers = direct
    ? { answered: [], unanswered: [], stoppedAt: null }
    : buildAnswers();
  log('req', '调用 DeepSeek ②「' + (direct ? '结论式路径生成' : '路径与关怀生成') +
    '」｜已答 ' + answers.answered.length + ' 项　[#' + myRun + ']');
  try {
    const r = await API.path(queryAtCall, excerptsAtCall, answers, intentAtCall);
    if (isStale(myRun)) { log('info', '#' + myRun + ' 已被新流程取代，丢弃旧路径结果'); return; }
    state.result = r.result;
    logDebug('②', r.debug);
    if (isStale(myRun)) return;
    log('ok', '路径生成完成：' + state.result.steps.length + ' 个模块' +
      (state.result.conclusion ? ' + 结论' : '') + ' + 3 段关怀　[#' + myRun + ']');
    return state.result;
  } catch (e) {
    if (!isStale(myRun)) abortFlow('路径生成失败：' + errText(e), myRun);
    return null;
  } finally {
    if (!isStale(myRun)) { loading(false); setStartBusy(false); }
  }
}
// 弹窗内过渡：缩小 → 显示「正在显示路径」；过渡至少可见 PATH_MIN_SHOW 后 resolve
function showPathTransition(myRun, flow) {
  return new Promise(resolve => {
    state.transitioning = true;
    shrinkModal(() => {
      if (isStale(myRun)) { state.transitioning = false; resolve(); return; }
      setPhase('path');
      setStep(4);
      $('pathTransitionSub').textContent = flow === 'direct'
        ? '问题已经明确，正在把结论式路径铺开…'
        : '正在把你选过的分岔，收拢成一条路…';
      state.transitioning = false;
      log('info', '弹窗已缩小，正在显示「正在显示路径」；此阶段不再展示文献');
      setTimeout(resolve, PATH_MIN_SHOW);
    });
  });
}
async function finishPath(myRun) {
  if (typeof myRun !== 'number') myRun = runId;
  const f = state.flow;
  state.bubbleLocked = true;
  state.pathPending = true;
  log('info', '泡泡阶段结束：弹窗缩小 → 弹窗内显示「正在显示路径」');
  // 过渡动画与 AI 生成并行，两者都就绪后才离开弹窗，避免额外等待
  const [, result] = await Promise.all([
    showPathTransition(myRun, f),
    generateResult(myRun)
  ]);
  if (isStale(myRun) || !result) return;   // 生成失败已由 abortFlow 停止
  state.pathPending = false;
  closeModal();
  presentResult(f);
}
function presentResult(flow) {
  renderResult(flow);
  switchView('result');
  setStep(4);
  state.resultShown = true;
  log('ok', '结果页已呈现：' + state.result.steps.length + ' 个路径模块带动画逐一淡入');
}
function renderResult(flow) {
  const r = state.result;
  const f = flow || state.flow;
  const srcTag = state.excerptSource === 'model' ? ' ｜ ⚠ 未用知乎 · AI 要点' : '';
  const meta = (f === 'direct'
    ? '结论式路径 · 无需泡泡'
    : '时间：' + $('timeFilter').selectedOptions[0].text +
      ' ｜ 作者：' + $('authorFilter').selectedOptions[0].text) + srcTag;
  $('routeMeta').textContent = meta;
  if ($('careFoot')) {
    $('careFoot').textContent = state.excerptSource === 'model'
      ? '三段内容来自上面这批 AI 参考要点，只是从「决策证据」换成了「情绪落点」。'
      : '三段内容来自上面这批知乎回答，只是从「决策证据」换成了「情绪落点」。';
  }
  $('resultTitle').textContent = r.title || (f === 'direct' ? '结论式路径' : '你的路径');
  $('resultOverview').textContent = r.overview || '';

  // 路径模块逐一淡入
  $('routeSteps').innerHTML = r.steps.map((s, i) =>
    '<div class="route-step fade-item" style="--d:' + (i * 0.16).toFixed(2) + 's">' +
      '<span class="sn">' + (i + 1) + '</span>' +
      '<span class="sl">' + esc(s.label) + '</span>' +
      (s.detail ? '<span class="sd">' + esc(s.detail) + '</span>' : '') +
      (s.evidenceIds && s.evidenceIds.length
        ? '<span class="src">依据：' + sourceLinks(s.evidenceIds) + '</span>' : '') +
    '</div>').join('');

  if (r.conclusion) {
    $('conclusionBox').innerHTML =
      '<div class="cl">' + esc(r.conclusion.label) + '</div>' +
      '<div class="cd">' + esc(r.conclusion.detail) + '</div>' +
      (r.conclusion.evidenceIds && r.conclusion.evidenceIds.length
        ? '<span class="cs">依据：' + sourceLinks(r.conclusion.evidenceIds) + '</span>' : '');
    show('conclusionBox');
  } else hide('conclusionBox');

  // v3.4：用户主动提前结束不给任何提示（truncatedNote 元素已从页面移除）

  const careMap = [['acknowledge', '承认代价'], ['release', '松绑焦虑'], ['action', '今天的一件小事']];
  $('careGrid').innerHTML = careMap.map(([k, fallbackTitle], i) => {
    const c = r.care[k] || {};
    const links = sourceLinks(c.evidenceIds);
    return '<div class="care-item fade-item" style="--d:' + (0.5 + i * 0.14).toFixed(2) + 's">' +
      '<b>' + esc(c.title || fallbackTitle) + '</b>' +
      '<p>' + esc(c.text || '') + '</p>' +
      (links ? '<span class="cs">来源：' + links + '</span>' : '') +
      '</div>';
  }).join('');
}

// ---------- 导出图片（纯 canvas，零依赖） ----------
function exportImage() {
  if (!state.result) return;
  const W = 900, pad = 40, r = state.result;
  const wrapText = (ctx, text, maxW) => {
    const lines = [];
    let line = '';
    for (const ch of String(text || '')) {
      if (ctx.measureText(line + ch).width > maxW) { lines.push(line); line = ch; }
      else line += ch;
    }
    if (line) lines.push(line);
    return lines;
  };
  const measure = document.createElement('canvas').getContext('2d');
  measure.font = '15px system-ui, "Microsoft YaHei", sans-serif';
  const innerW = W - pad * 2 - 40;
  const stepLines = r.steps.map(s =>
    wrapText(measure, s.label, innerW).concat(wrapText(measure, s.detail || '', innerW)));
  const conclusionLines = r.conclusion
    ? wrapText(measure, r.conclusion.detail || '', W - pad * 2 - 40) : [];
  const overviewLines = wrapText(measure, r.overview || '', W - pad * 2 - 40);

  let H = 190 + overviewLines.length * 22;
  stepLines.forEach(lines => { H += 30 + lines.length * 22; });
  if (r.conclusion) H += 46 + conclusionLines.length * 22;
  const careLines = ['acknowledge', 'release', 'action'].map(k =>
    wrapText(measure, (r.care[k] || {}).text || '', (W - pad * 2 - 60) / 3 - 20));
  H += 120 + Math.max(...careLines.map(l => l.length)) * 20;

  const c = document.createElement('canvas');
  const dpr = 2;
  c.width = W * dpr; c.height = H * dpr;
  const ctx = c.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.fillStyle = '#f5f7fb'; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = '#ffffff';
  roundRect(ctx, 16, 16, W - 32, H - 32, 16); ctx.fill();

  let y = 56;
  ctx.fillStyle = '#1b2233'; ctx.font = 'bold 26px system-ui, "Microsoft YaHei", sans-serif';
  ctx.fillText(r.title || '知前带后 · 我的路径图', pad, y);
  y += 26;
  ctx.fillStyle = '#5c6880'; ctx.font = '13px system-ui, "Microsoft YaHei", sans-serif';
  ctx.fillText('困惑：' + state.query.slice(0, 46), pad, y);
  y += 26;
  ctx.fillStyle = '#6b7a94'; ctx.font = '12.5px system-ui, "Microsoft YaHei", sans-serif';
  overviewLines.forEach(ln => { ctx.fillText(ln, pad, y); y += 20; });
  y += 12;

  ctx.fillStyle = '#4f46e5'; ctx.font = 'bold 14px system-ui, "Microsoft YaHei", sans-serif';
  ctx.fillText(state.flow === 'direct' ? '分析路径' : '我的路径', pad, y); y += 24;
  stepLines.forEach((lines, i) => {
    ctx.fillStyle = '#eef0ff';
    roundRect(ctx, pad, y - 16, W - pad * 2, 18 + lines.length * 22, 10); ctx.fill();
    ctx.fillStyle = '#4f46e5'; ctx.font = 'bold 12px system-ui';
    ctx.fillText('第 ' + (i + 1) + ' 步', pad + 14, y + 2);
    ctx.fillStyle = '#252a6b'; ctx.font = '14px system-ui, "Microsoft YaHei", sans-serif';
    lines.forEach((ln, j) => ctx.fillText(ln, pad + 14, y + 24 + j * 22));
    y += 26 + lines.length * 22;
  });

  if (r.conclusion) {
    y += 10;
    ctx.fillStyle = '#b45309'; ctx.font = 'bold 14px system-ui, "Microsoft YaHei", sans-serif';
    ctx.fillText(r.conclusion.label, pad, y); y += 22;
    ctx.fillStyle = '#5b4433'; ctx.font = '13.5px system-ui, "Microsoft YaHei", sans-serif';
    conclusionLines.forEach(ln => { ctx.fillText(ln, pad, y); y += 22; });
  }

  y += 18;
  ctx.fillStyle = '#ea6a2c'; ctx.font = 'bold 15px system-ui, "Microsoft YaHei", sans-serif';
  ctx.fillText('走这条路，也照顾好做选择的自己', pad, y); y += 26;
  const titles = ['承认代价', '松绑焦虑', '今天的一件小事'];
  const colW = (W - pad * 2 - 30) / 3;
  careLines.forEach((lines, i) => {
    const x = pad + i * (colW + 15);
    ctx.fillStyle = '#ffffff';
    roundRect(ctx, x, y - 16, colW - 10, 60 + lines.length * 20, 10); ctx.fill();
    ctx.fillStyle = '#0d9488'; ctx.font = 'bold 13px system-ui';
    ctx.fillText(titles[i], x + 12, y + 4);
    ctx.fillStyle = '#4a5366'; ctx.font = '12.5px system-ui, "Microsoft YaHei", sans-serif';
    lines.forEach((ln, j) => ctx.fillText(ln, x + 12, y + 26 + j * 20));
  });

  ctx.fillStyle = '#9aa4b8'; ctx.font = '11px system-ui';
  const foot = state.excerptSource === 'model'
    ? '注意！未使用知乎搜索 · 参考资料与结论均由 DeepSeek 按当前困惑现生成，非真人经历、非官方统计'
    : '真人摘录来自知乎开放平台 · 结论均为 DeepSeek 基于摘录生成，非官方统计';
  ctx.fillText(foot, pad, H - 28);

  const a = document.createElement('a');
  a.download = '知前带后-' + (state.flow === 'direct' ? '结论' : '路径图') + '.png';
  a.href = c.toDataURL('image/png');
  a.click();
  log('ok', '导出图片完成');
}
function roundRect(ctx, x, y, w, h, rad) {
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

// ---------- 事件绑定 ----------
function bind() {
  // 三模块主导航
  document.querySelectorAll('.module-tab').forEach(t =>
    t.addEventListener('click', () => switchModule(t.dataset.module)));

  // 困惑广场
  $('plazaRefreshBtn').addEventListener('click', () => loadPlaza());
  document.querySelectorAll('#plazaSorts .sort-btn').forEach(b =>
    b.addEventListener('click', () => {
      if (plazaSort === b.dataset.sort) return;
      plazaSort = b.dataset.sort;
      paintSortButtons();
      loadPlaza();
    }));
  $('plazaList').addEventListener('click', ev => {
    const like = ev.target.closest('.pc-like');
    if (like) { ev.stopPropagation(); togglePlazaLike(like.dataset.like, like); return; }
    const card = ev.target.closest('.plaza-card');
    if (card) showPlazaDetail(card.dataset.id);
  });
  $('plazaCloseBtn').addEventListener('click', closePlazaDetail);
  $('plazaScrim').addEventListener('click', closePlazaDetail);

  // 结果页：公开到广场
  $('publishBtn').addEventListener('click', publishResult);

  // 账号：登录 / 注册切换
  $('authSwitch').addEventListener('click', ev => {
    const btn = ev.target.closest('[data-auth]');
    if (btn) setAuthMode(btn.dataset.auth);
  });

  $('loginForm').addEventListener('submit', async ev => {
    ev.preventDefault();
    const username = $('loginUsername').value.trim(), password = $('loginPassword').value;
    if (!username || !password) { toast('请输入用户名和密码'); return; }
    const btn = $('loginBtn'); btn.disabled = true; btn.textContent = '登录中…';
    try {
      const d = await API.login(username, password);
      // 明确不合并：丢弃本浏览器登录前的匿名卡片缓存，只恢复账号原 Visitor 的历史。
      try { sessionStorage.removeItem(MY_POSTS_KEY); } catch (e) {}
      serverPostIds = []; serverPosts = [];
      toast('登录成功，已恢复账号历史：' + (d.username || ''), 3200);
      $('loginPassword').value = '';
      await refreshQuota();
      loadMe();
      if (state.view === 'plaza') loadPlaza();
    } catch (e) {
      toast('登录失败：' + errText(e), 3500);
    } finally { btn.disabled = false; btn.textContent = '登录并恢复历史'; }
  });

  // 轻量注册（注册后自动建立登录会话，方便以后换浏览器恢复）
  $('registerForm').addEventListener('submit', async ev => {
    ev.preventDefault();
    const username = $('regUsername').value.trim(), password = $('regPassword').value;
    if (username.length < 3) { toast('用户名至少 3 位'); return; }
    if (password.length < 8) { toast('密码至少 8 位'); return; }
    const btn = $('registerBtn'); btn.disabled = true; btn.textContent = '注册中…';
    try {
      const d = await API.register(username, password);
      toast('注册成功，已登录并绑定当前身份');
      log('ok', '轻量注册成功：' + d.username);
      $('regPassword').value = '';
      await refreshQuota();
      loadMe();
    } catch (e) {
      toast('注册失败：' + errText(e), 3500);
      log('err', '注册失败：' + errText(e));
    } finally { btn.disabled = false; btn.textContent = '注册并绑定身份'; }
  });

  // 退出登录：事件委托，按钮由 loadMe 动态插入
  $('meRegistered').addEventListener('click', async ev => {
    if (!ev.target.closest('#logoutBtn')) return;
    const btn = ev.target.closest('#logoutBtn'); btn.disabled = true;
    try {
      await API.logout();
      try { sessionStorage.removeItem(MY_POSTS_KEY); } catch (e) {}
      serverPostIds = []; serverPosts = [];
      toast('已退出登录，已切换为匿名身份');
      await refreshQuota();
      loadMe();
      if (state.view === 'plaza') loadPlaza();
    } catch (e) {
      toast('退出失败：' + errText(e), 3500);
      btn.disabled = false;
    }
  });

  $('startBtn').addEventListener('click', start);
  $('queryInput').addEventListener('keydown', e => { if (e.key === 'Enter') start(); });
  $('queryInput').addEventListener('input', () => {
    $('inputCount').textContent = $('queryInput').value.length + ' / 120';
  });
  // chip 由 /api/try-this 动态渲染，改用事件委托，后插入的节点同样可点
  document.addEventListener('click', ev => {
    const c = ev.target.closest('.chip[data-q]');
    if (!c) return;
    const q = c.dataset.q || '';
    if (state.phase !== 'none') cancelFlow('从「先试着」换一个困惑');
    else if (state.view === 'result') { switchView('home'); setStep(1); }
    $('queryInput').value = q.slice(0, 120);
    $('inputCount').textContent = $('queryInput').value.length + ' / 120';
    log('user', '从「先试着」选择示例困惑：' + q);
    window.scrollTo({ top: 0, behavior: 'smooth' });
    $('queryInput').focus();
  });

  // v0.9.3：拆解流程弹窗一旦开始就绑定了额度与 runKey，误触清空会让前端状态
  // 与后端不一致，且再次「开始拆解」会重复扣额度。因此点遮罩 / 按 Esc 都不关闭。
  // 唯一退出入口是右上角 ✕：知乎 502 / 模型失败时流程会停下，必须留一个显式出口，
  // 否则用户会被锁死在弹窗里。
  // v0.9.4：✕ 改为二次确认。本次拆解在 /api/excerpts 已扣额度，误触作废后用户
  // 常以为「还没开始、能退回」，所以明确告知「已消耗额度不退回」再决定是否退出。
  // 沿用项目既有 window.confirm 惯例（见撤回公开路径），不新增 DOM / z-index 状态，
  // 浏览器级模态框天然不会被「点外面」或 Esc 绕过。
  // 只绑 #overlay 内的 ✕，避免误绑广场详情的 .modal-close。
  document.querySelectorAll('#overlay .modal-close').forEach(b =>
    b.addEventListener('click', () => {
      if (!window.confirm('退出本次？已消耗额度不退回')) return;
      cancelFlow('用户二次确认后退出本次拆解');
    }));
  $('scrim').addEventListener('click', () => {
    if (state.phase === 'none') return;
    toast('拆解进行中，点外面不会关闭；如需退出请点右上角 ✕ 并确认');
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (!$('plazaOverlay').classList.contains('hidden')) closePlazaDetail();
    // 流程弹窗刻意不响应 Esc，避免误触清空整轮拆解
  });

  // 经历卡片：展开 / 收起完整摘录（纯展示层，零接口调用）
  $('excerpts').addEventListener('click', ev => {
    const btn = ev.target.closest('.es-toggle');
    if (!btn) return;
    const card = btn.closest('.excerpt');
    const brief = card.querySelector('.es-brief');
    const full = card.querySelector('.es-full');
    if (!brief || !full) return;
    const expanding = full.classList.contains('hidden');
    full.classList.toggle('hidden', !expanding);
    brief.classList.toggle('hidden', expanding);
    btn.textContent = expanding ? '收起 ↑' : '展开完整摘录 ↓';
    log('info', (expanding ? '展开' : '收起') + '摘录 #' + btn.dataset.exid + ' 的完整内容（纯展示，未调用接口）');
  });
  $('timeFilter').addEventListener('change', () => {
    if (state.excerpts.length) { renderExcerpts(false); log('info', '筛选：时间 → ' + $('timeFilter').selectedOptions[0].text); }
  });
  $('authorFilter').addEventListener('change', () => {
    if (state.excerpts.length) { renderExcerpts(false); log('info', '筛选：作者 → ' + $('authorFilter').selectedOptions[0].text); }
  });

  // 泡泡 / 结果
  $('backBtn').addEventListener('click', goBack);
  $('stopBtn').addEventListener('click', stopNow);
  $('exportBtn').addEventListener('click', exportImage);
  $('restartBtn').addEventListener('click', () => {
    cancelFlow('换一个困惑');
    $('queryInput').value = '';
    $('inputCount').textContent = '0 / 120';
    $('queryInput').focus();
  });
  $('navHomeBtn').addEventListener('click', () => {
    if (state.phase !== 'none') cancelFlow('用户点导航回首页');
    else {
      // 主动点「回首页」是明确要回到输入区，不再自动恢复结果页；
      // 切模块 tab（广场/我）则保留 resultShown，切回来仍在结果页。
      state.resultShown = false;
      switchView('home'); setStep(1);
    }
  });

  // ---------- 外观设置（「我」最下方）：与 head 首帧主题状态机联动 ----------
  // 三态规则（随系统 / 浅色 / 深色）与悬浮泡泡的显隐都由 window.__fypTheme 持有，
  // 这里只负责把设置项 UI 与状态同步；切换后 head 脚本会广播 fyp-theme-change。
  const themeApi = window.__fypTheme;
  function syncThemeSettings() {
    if (!themeApi) return;
    const mode = themeApi.getMode();
    document.querySelectorAll('#themeModeSeg button').forEach(b =>
      b.classList.toggle('active', b.dataset.mode === mode));
    const show = $('orbShowToggle');
    if (show) show.checked = themeApi.getOrbShow();
  }
  document.querySelectorAll('#themeModeSeg button').forEach(b =>
    b.addEventListener('click', () => { if (themeApi) themeApi.setMode(b.dataset.mode); }));
  const orbToggle = $('orbShowToggle');
  if (orbToggle) orbToggle.addEventListener('change', () => {
    if (themeApi) themeApi.setOrbShow(orbToggle.checked);
  });
  window.addEventListener('fyp-theme-change', syncThemeSettings);
  window.addEventListener('fyp-orb-change', syncThemeSettings);
  syncThemeSettings();
}
bind();
init();
