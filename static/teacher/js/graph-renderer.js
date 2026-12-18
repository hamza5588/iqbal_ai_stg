/**
 * Draws the ```graph blocks of chat answers with JSXGraph.
 * The server (app/utils/graph_blocks.py) has already checked the equation and worked out the
 * intercepts, turning points and window; nothing is calculated here except the curve itself.
 *
 * Loaded by chat-response-formatter.js. JSXGraph is fetched only when a page has a graph.
 */
(function (global) {
  'use strict';

  var VERSION = '1.14.4';
  var BASE = 'https://cdn.jsdelivr.net/npm/jsxgraph@' + VERSION + '/distrib/';
  var COLORS = ['#2563eb', '#dc2626', '#059669', '#d97706'];
  // Numbers, x, y, operators and these functions only: never anything else from a message.
  var SAFE = /^(?:\d+(?:\.\d+)?(?:e-?\d+)?|asin|acos|atan|sin|cos|tan|sqrt|abs|exp|ln|[xy]|[-+*/^()])+$/;
  var loading = null;
  // Light grid and grey numbers: the curves and the marked points are what the eye should find first.
  var AXIS_TICKS = {
    strokeColor: '#e2e8f0', strokeOpacity: 1, minorTicks: 0,
    label: { fontSize: 11, strokeColor: '#64748b', cssClass: 'iq-tick', highlightCssClass: 'iq-tick' }
  };
  var nextId = 0;

  function loadLibrary() {
    if (global.JXG && global.JXG.JSXGraph) return Promise.resolve(global.JXG);
    if (loading) return loading;
    loading = new Promise(function (resolve, reject) {
      var css = document.createElement('link');
      css.rel = 'stylesheet';
      css.href = BASE + 'jsxgraph.css';
      document.head.appendChild(css);
      var script = document.createElement('script');
      script.src = BASE + 'jsxgraphcore.js';
      script.onload = function () { global.JXG ? resolve(global.JXG) : reject(new Error('JSXGraph missing')); };
      script.onerror = function () { loading = null; reject(new Error('JSXGraph did not load')); };
      document.head.appendChild(script);
    });
    return loading;
  }

  function number(v) { return typeof v === 'number' && isFinite(v); }

  /** The block's data when it is complete and safe to draw, otherwise null. */
  function parse(json) {
    var g;
    try { g = JSON.parse(json); } catch (e) { return null; }
    if (!g || g.v !== 1 || !Array.isArray(g.curves) || !g.curves.length) return null;
    if (!Array.isArray(g.window) || g.window.length !== 4 || !g.window.every(number)) return null;
    var ok = g.curves.length <= 4 && g.curves.every(function (c) {
      return c && (c.kind === 'vertical'
        ? number(c.x)
        : (c.kind === 'function' || c.kind === 'implicit') && typeof c.expr === 'string' &&
          c.expr.length < 1000 && SAFE.test(c.expr));
    });
    return ok ? g : null;
  }

  function draw(JXG, host, g) {
    var area = host.querySelector('.iq-graph-board');
    area.id = 'iqGraph' + (++nextId);
    var board = JXG.JSXGraph.initBoard(area.id, {
      boundingbox: g.window,
      keepaspectratio: !!g.equal,
      axis: true,
      showCopyright: false,
      showNavigation: false, // zoom with Shift + wheel or two fingers; the arrow bar only cluttered the picture
      resize: { enabled: false }, // see keepSize(): the built-in one misses a resize while hidden
      pan: { enabled: true, needShift: false, needTwoFingers: true },
      zoom: { wheel: true, needShift: true, pinch: true },
      defaultAxes: {
        x: { name: 'x', withLabel: true, strokeColor: '#475569', label: { position: 'rt', offset: [-8, 14], cssClass: 'iq-axis-name' }, ticks: AXIS_TICKS },
        y: { name: 'y', withLabel: true, strokeColor: '#475569', label: { position: 'rt', offset: [10, -4], cssClass: 'iq-axis-name' }, ticks: AXIS_TICKS }
      }
    });
    g.curves.forEach(function (c, i) {
      var style = { strokeColor: COLORS[i], strokeWidth: 2.5, highlight: false, fixed: true };
      if (c.kind === 'vertical') {
        board.create('line', [[c.x, 0], [c.x, 1]], Object.assign({ point1: { visible: false }, point2: { visible: false } }, style));
      } else if (c.kind === 'implicit') {
        board.create('implicitcurve', [board.jc.snippet(c.expr, true, 'x, y', true)], style);
      } else {
        board.create('functiongraph', [board.jc.snippet(c.expr, true, 'x', true)], style);
      }
    });
    (Array.isArray(g.points) ? g.points : []).slice(0, 14).forEach(function (p) {
      if (!p || !number(p.x) || !number(p.y)) return;
      board.create('point', [p.x, p.y], {
        name: String(p.label || '').replace(/[^\d.,()\- ]/g, ''),
        fixed: true,
        size: 2.5,
        highlight: false,
        color: p.kind === 'crossing' ? '#7c3aed' : '#111827',
        strokeColor: '#fff',
        strokeWidth: 1.5,
        label: { fontSize: 12, offset: p.kind === 'turning' ? [8, -12] : [8, 12], highlight: false,
          cssClass: 'iq-point-label', highlightCssClass: 'iq-point-label' }
      });
    });
    return board;
  }

  /** Fit the drawing to its box again after the box changed, also when that happened on a hidden tab. */
  function keepSize(board, area) {
    if (typeof ResizeObserver !== 'function') return;
    new ResizeObserver(function () {
      var w = area.clientWidth, h = area.clientHeight;
      if (!w || !h || (Math.abs(w - board.canvasWidth) < 2 && Math.abs(h - board.canvasHeight) < 2)) return;
      board.resizeContainer(w, h, true);
    }).observe(area);
  }

  /** Placeholder for one block; draw() fills it once the message is on the page. */
  function placeholder(json) {
    var g = parse(json);
    if (!g) return '';
    var host = document.createElement('div');
    var box = document.createElement('div');
    box.className = 'iq-graph tex2jax_ignore';
    box.setAttribute('data-graph', json);
    if (g.title) {
      var title = document.createElement('div');
      title.className = 'iq-graph-title';
      title.textContent = String(g.title);
      box.appendChild(title);
    }
    var legend = document.createElement('div');
    legend.className = 'iq-graph-legend';
    g.curves.forEach(function (c, i) {
      var item = document.createElement('span');
      item.style.color = COLORS[i];
      item.textContent = String(c.label || '');
      legend.appendChild(item);
    });
    box.appendChild(legend);
    var area = document.createElement('div');
    area.className = 'iq-graph-board';
    box.appendChild(area);
    host.appendChild(box);
    return host.innerHTML;
  }

  function drawOne(JXG, host) {
    if (host.getAttribute('data-drawn')) return;
    var g = parse(host.getAttribute('data-graph') || '');
    if (!g) return;
    host.setAttribute('data-drawn', '1');
    try {
      keepSize(draw(JXG, host, g), host.querySelector('.iq-graph-board'));
    } catch (e) {
      console.warn('Graph could not be drawn:', e);
      host.classList.add('iq-graph-failed');
    }
  }

  /** Draw every graph inside `root`; a graph in a hidden panel waits until it is shown. */
  function render(root) {
    var hosts = root ? Array.prototype.slice.call(root.querySelectorAll('.iq-graph:not([data-drawn])')) : [];
    if (!hosts.length) return Promise.resolve();
    return loadLibrary().then(function (JXG) {
      hosts.forEach(function (host) {
        if (host.querySelector('.iq-graph-board').clientWidth > 0 || typeof IntersectionObserver !== 'function') {
          drawOne(JXG, host);
          return;
        }
        var seen = new IntersectionObserver(function (entries) {
          if (!entries.some(function (e) { return e.isIntersecting; })) return;
          seen.disconnect();
          drawOne(JXG, host);
        });
        seen.observe(host);
      });
    }).catch(function (e) {
      console.warn('Graph library unavailable:', e);
      hosts.forEach(function (host) { host.classList.add('iq-graph-failed'); });
    });
  }

  /** The text of an element without axis numbers and point labels (Listen / Copy buttons). */
  function textWithoutGraphs(el) {
    if (!el) return '';
    var boards = Array.prototype.slice.call(el.querySelectorAll('.iq-graph-board'));
    boards.forEach(function (b) { b.style.display = 'none'; });
    var text = el.innerText || el.textContent || '';
    boards.forEach(function (b) { b.style.display = ''; });
    return text;
  }

  global.IqGraph = { placeholder: placeholder, render: render, textWithoutGraphs: textWithoutGraphs };
})(typeof window !== 'undefined' ? window : this);
