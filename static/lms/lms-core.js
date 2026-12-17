/** LMS shared utilities — modals, toast, API helpers */
(function (global) {
  if (typeof global.escapeHtml !== 'function') {
    global.escapeHtml = function (s) {
      return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    };
  }

  /* Per-question dwell clock for quiz / diagnostic / Learning Chat.
     Tracks absolute seconds while a question key is active; pauses when the
     tab is hidden or the tracker is paused. Clients send totals with answers.
     Optional opts.idleMs: stop counting that long after the last real user input
     (Practice / Learning Chat). Without it (quiz, diagnostic) behaviour is unchanged. */
  global.lmsQuestionDwell = function (opts) {
    var totals = {};
    var key = null;
    var started = null;
    var paused = true;
    var idleMs = opts && Number(opts.idleMs) > 0 ? Number(opts.idleMs) : 0;
    var lastActivity = Date.now();

    function flush() {
      if (key == null || started == null || paused) return;
      var now = Date.now();
      var end = idleMs ? Math.min(now, Math.max(started, lastActivity + idleMs)) : now;
      var add = Math.max(0, Math.round((end - started) / 1000));
      if (add > 0) totals[key] = (totals[key] || 0) + add;
      started = now;
    }

    if (idleMs && typeof document !== 'undefined') {
      var onActivity = function (e) {
        if (e && e.isTrusted === false) return;
        var now = Date.now();
        // Returning after an idle gap: close the capped stretch first, so the gap is not counted.
        if (now - lastActivity >= idleMs) flush();
        lastActivity = now;
      };
      ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart', 'scroll', 'input'].forEach(function (t) {
        document.addEventListener(t, onActivity, { passive: true, capture: true });
      });
    }

    return {
      seed: function (map) {
        Object.keys(map || {}).forEach(function (k) {
          var v = Number(map[k]) || 0;
          if (v > 0) totals[k] = Math.max(totals[k] || 0, v);
        });
      },
      switchTo: function (k) {
        flush();
        key = k == null ? null : String(k);
        started = Date.now();
        lastActivity = started;
        paused = key == null;
      },
      pause: function () {
        flush();
        paused = true;
      },
      resume: function () {
        if (!paused || key == null) return;
        started = Date.now();
        lastActivity = started;
        paused = false;
      },
      seconds: function (k) {
        flush();
        var use = k == null ? key : String(k);
        return use == null ? 0 : (totals[use] || 0);
      },
      all: function () {
        flush();
        var out = {};
        Object.keys(totals).forEach(function (k) { out[k] = totals[k]; });
        return out;
      },
      stop: function () {
        flush();
        key = null;
        started = null;
        paused = true;
      }
    };
  };

  global.lmsFormatDuration = function (sec) {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    if (sec < 60) return sec + 's';
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    if (m < 60) return s ? (m + 'm ' + s + 's') : (m + 'm');
    var h = Math.floor(m / 60);
    m = m % 60;
    return m ? (h + 'h ' + m + 'm') : (h + 'h');
  };

  global.lmsShowToast = function (msg, type) {
    var existing = document.getElementById('lmsToast');
    if (!existing) {
      existing = document.createElement('div');
      existing.id = 'lmsToast';
      existing.className = 'lms-toast';
      document.body.appendChild(existing);
    }
    existing.textContent = msg;
    existing.className = 'lms-toast show' + (type === 'error' ? ' error' : '');
    clearTimeout(existing._timer);
    existing._timer = setTimeout(function () {
      existing.className = 'lms-toast' + (type === 'error' ? ' error' : '');
    }, 3200);
    if (typeof global.showToast === 'function' && type !== 'silent') {
      try { global.showToast(msg, type === 'error' ? 'error' : 'success', 3000); } catch (e) { /* ignore */ }
    }
  };

  /* ---- Answer feedback & motivation (shared by Learning Chat + practice) ---- */
  global.lmsFeedback = (function () {
    var PRAISE = [
      'Good job!', 'Well done!', 'You got it!', 'Nice work!', 'Excellent!',
      'Spot on!', 'Great thinking!', 'That\'s right!', 'Brilliant!', 'Perfect!'
    ];
    var STREAK = [
      '', '', '2 in a row!', '3 in a row — on fire!', '4 straight!',
      '5 in a row — unstoppable!'
    ];

    function reduceMotion() {
      try {
        return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      } catch (e) { return false; }
    }
    function soundEnabled() {
      try { return localStorage.getItem('lms_sound') !== 'off'; } catch (e) { return true; }
    }
    function toggleSound() {
      var on = !soundEnabled();
      try { localStorage.setItem('lms_sound', on ? 'on' : 'off'); } catch (e) { /* ignore */ }
      return on;
    }

    function praise(streak) {
      var base = PRAISE[Math.floor(Math.random() * PRAISE.length)];
      var s = streak && STREAK[Math.min(streak, STREAK.length - 1)];
      return s ? (base + ' ' + s) : base;
    }

    var _actx = null;
    function cue(kind) {
      if (!soundEnabled()) return;
      try {
        var Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return;
        _actx = _actx || new Ctx();
        var now = _actx.currentTime;
        var notes = kind === 'error' ? [311.1, 246.9] : [587.3, 784.0];
        notes.forEach(function (f, i) {
          var osc = _actx.createOscillator();
          var g = _actx.createGain();
          osc.type = 'sine';
          osc.frequency.value = f;
          var t = now + i * 0.09;
          g.gain.setValueAtTime(0.0001, t);
          g.gain.exponentialRampToValueAtTime(0.16, t + 0.02);
          g.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
          osc.connect(g); g.connect(_actx.destination);
          osc.start(t); osc.stop(t + 0.18);
        });
      } catch (e) { /* audio is best-effort */ }
    }

    function celebrate(message) {
      cue('success');
      if (reduceMotion()) { if (message) global.lmsShowToast(message, 'success'); return; }
      var host = document.createElement('div');
      host.className = 'lms-celebrate';
      host.innerHTML =
        '<div class="lms-celebrate-badge">' +
        '<span class="lms-celebrate-icon">👍</span>' +
        (message ? '<span class="lms-celebrate-msg">' + global.escapeHtml(message) + '</span>' : '') +
        '</div>';
      document.body.appendChild(host);
      setTimeout(function () { host.classList.add('out'); }, 1100);
      setTimeout(function () { if (host.parentNode) host.parentNode.removeChild(host); }, 1600);
    }

    function markOption(el, kind) {
      if (!el) return;
      el.classList.add(kind === 'wrong' ? 'lms-opt-wrong' : 'lms-opt-correct');
      if (kind === 'wrong' && !reduceMotion()) {
        el.classList.add('lms-shake');
        setTimeout(function () { el.classList.remove('lms-shake'); }, 500);
      }
    }
    function clearOptionMarks(container) {
      var root = container || document;
      root.querySelectorAll('.lms-opt-wrong, .lms-opt-correct').forEach(function (n) {
        n.classList.remove('lms-opt-wrong', 'lms-opt-correct', 'lms-shake');
      });
    }

    return {
      praise: praise, cue: cue, celebrate: celebrate,
      markOption: markOption, clearOptionMarks: clearOptionMarks,
      soundEnabled: soundEnabled, toggleSound: toggleSound
    };
  })();

  /* ---- Reusable copy-to-clipboard (question text, tutor replies, ...) ---- */
  global.lmsCopyToClipboard = function (text, btn, doneLabel) {
    text = String(text == null ? '' : text);
    var done = function () {
      if (!btn) return;
      var prev = btn.textContent;
      btn.textContent = doneLabel || 'Copied';
      setTimeout(function () { btn.textContent = prev; }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(function () { done(); });
    } else {
      var ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch (e) { /* ignore */ }
      document.body.removeChild(ta);
      done();
    }
  };

  /* Block copy/cut/context-menu on diagnostic + quiz taking surfaces only.
     AI Tutor and Learning Chat keep copy enabled. */
  var _assessCopyGuardOn = false;
  var _assessCopySelectors = '#lmsDiagBody, #lmsQuizTaking, .lms-quiz-taking, .sd-q-box, .lms-diag-surface';
  function _assessCopyTarget(el) {
    try {
      return !!(el && el.closest && el.closest(_assessCopySelectors));
    } catch (e) {
      return false;
    }
  }
  function _onAssessCopyBlock(e) {
    if (!_assessCopyGuardOn) return;
    var t = e.target;
    if (_assessCopyTarget(t) || (window.getSelection && _assessCopyTarget(window.getSelection().anchorNode))) {
      e.preventDefault();
      return false;
    }
  }
  function _onAssessKeyBlock(e) {
    if (!_assessCopyGuardOn) return;
    var key = (e.key || '').toLowerCase();
    if ((e.ctrlKey || e.metaKey) && (key === 'c' || key === 'x' || key === 'a')) {
      if (_assessCopyTarget(e.target) || (window.getSelection && _assessCopyTarget(window.getSelection().anchorNode))) {
        e.preventDefault();
        return false;
      }
    }
  }
  global.lmsSetAssessmentCopyGuard = function (enabled) {
    _assessCopyGuardOn = !!enabled;
    document.documentElement.classList.toggle('lms-no-copy-assess', _assessCopyGuardOn);
    if (enabled && !document.documentElement.dataset.lmsCopyGuardBound) {
      document.addEventListener('copy', _onAssessCopyBlock, true);
      document.addEventListener('cut', _onAssessCopyBlock, true);
      document.addEventListener('contextmenu', _onAssessCopyBlock, true);
      document.addEventListener('keydown', _onAssessKeyBlock, true);
      document.documentElement.dataset.lmsCopyGuardBound = '1';
    }
  };

  /* ---- Adjustable text size for question/answer/tutor content (DIL
     feedback: readability). Persisted per browser, applied via a CSS
     custom property so every LMS surface (--lms-font-scale) picks it up
     without re-rendering. ---- */
  var _FONT_STEP_MIN = -2, _FONT_STEP_MAX = 3;
  function _fontStep() {
    try {
      var v = parseInt(localStorage.getItem('lms_font_step') || '0', 10);
      return isNaN(v) ? 0 : Math.max(_FONT_STEP_MIN, Math.min(_FONT_STEP_MAX, v));
    } catch (e) { return 0; }
  }
  function _applyFontScale() {
    var scale = (1 + _fontStep() * 0.1).toFixed(2);
    try { document.documentElement.style.setProperty('--lms-font-scale', scale); } catch (e) { /* ignore */ }
  }
  global.lmsStepFont = function (delta) {
    var step = Math.max(_FONT_STEP_MIN, Math.min(_FONT_STEP_MAX, _fontStep() + delta));
    try { localStorage.setItem('lms_font_step', String(step)); } catch (e) { /* ignore */ }
    _applyFontScale();
    return step;
  };
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', _applyFontScale);
    } else {
      _applyFontScale();
    }
  }

  global.lmsOpenModal = function (id) {
    var el = document.getElementById(id);
    if (!el) return;
    el.classList.add('open');
    el.classList.remove('hidden');
    el.style.display = 'flex';
    el.style.alignItems = 'center';
    el.style.justifyContent = 'center';
    document.body.style.overflow = 'hidden';
  };

  global.lmsCloseModal = function (id) {
    var el = document.getElementById(id);
    if (!el) return;
    el.classList.remove('open');
    el.classList.add('hidden');
    el.style.display = 'none';
    document.body.style.overflow = '';
  };

  global.lmsApi = async function (url, opts) {
    opts = opts || {};
    var res = await fetch(url, Object.assign({ credentials: 'include' }, opts));
    var contentType = res.headers.get('content-type') || '';
    if (!contentType.includes('application/json')) {
      var text = await res.text();
      throw new Error(res.status >= 500 ? 'Server error — try restarting the app and retry.' : (text.slice(0, 120) || 'Request failed'));
    }
    var body = await res.json();
    if (!res.ok) {
      var errMsg = (body.error && body.error.message) || body.message || body.error || 'Request failed';
      var apiError = new Error(typeof errMsg === 'string' ? errMsg : JSON.stringify(errMsg));
      // Callers that react to a specific refusal (e.g. "unanswered_questions") read these.
      apiError.code = (body.error && body.error.code) || null;
      apiError.details = (body.error && body.error.details) || null;
      throw apiError;
    }
    return body.data !== undefined ? body.data : body;
  };

  global.lmsMasteryBadge = function (status) {
    var map = { mastered: 'green', improving: 'blue', needs_practice: 'yellow', weak: 'red' };
    var cls = map[status] || 'blue';
    return '<span class="lms-badge lms-badge-' + cls + '">' + escapeHtml(status || 'unknown') + '</span>';
  };

  var _LABEL_ONLY_RE = /^\s*[\(\[]?[A-Da-d][\)\].:]?\s*$/;
  var _LABEL_PREFIX_RE = /^\s*[\(\[]?([A-Da-d])(?:[\)\].:\-]\s+|\s+(?=\())/;
  var _SUPER_MAP = { '⁰':'0','¹':'1','²':'2','³':'3','⁴':'4','⁵':'5','⁶':'6','⁷':'7','⁸':'8','⁹':'9','⁺':'+','⁻':'-','⁽':'(','⁾':')' };
  var _FUNC_NAMES = { log:1, ln:1, sin:1, cos:1, tan:1, sec:1, csc:1, cot:1, exp:1, lim:1, max:1, min:1 };

  function lmsIsLabelOnly(str) {
    return _LABEL_ONLY_RE.test(String(str || ''));
  }

  function lmsStripOptionLabelPrefix(str) {
    var s = String(str || '').trim();
    if (!s || lmsIsLabelOnly(s)) return s;
    var stripped = s.replace(_LABEL_PREFIX_RE, '').trim();
    return stripped || s;
  }

  function lmsIsBrokenMathBlob(str) {
    var s = String(str || '').trim();
    if (!s || /\s/.test(s)) return false;
    return s.length > 40 && /[A-Za-z]{8,}/.test(s);
  }

  function lmsLooksLikeRawLatex(str) {
    return /\\(frac|sqrt|text|pm|neq|leq|geq|cdot|times|left|right|alpha|beta|theta|pi|infty|partial|sum|int|dots|ldots|cdots|div|log|sin|cos|tan)\b/.test(str)
      || /\^\{/.test(str);
  }

  function lmsUnicodeSupersToLatex(s) {
    return String(s || '').replace(/[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾]+/g, function (chunk) {
      var body = '';
      for (var i = 0; i < chunk.length; i++) body += _SUPER_MAP[chunk[i]] || chunk[i];
      return '^{' + body + '}';
    });
  }

  function lmsImplicitExponents(s) {
    return String(s || '').replace(/([A-Za-z])(?!\^)(\d+)/g, function (m, letter, digits, offset, full) {
      var start = offset;
      while (start > 0 && /[A-Za-z]/.test(full.charAt(start - 1))) start--;
      // A TeX command ("\neq1", "\pm5", "\times10" as the math editor writes them): the digit is
      // an operand, never a power.
      if (start > 0 && full.charAt(start - 1) === '\\') return letter + ' ' + digits;
      var word = full.slice(start, offset + 1).toLowerCase();
      if (_FUNC_NAMES[word]) return m;
      return letter + '^{' + digits + '}';
    });
  }

  function lmsLooksLikeMathLine(s) {
    s = lmsUnsquashEnglish(String(s || '').trim());
    if (!s || s.length > 120) return false;
    if (/^(simplify|find|solve|evaluate|compute|expand|factor)\s*:?\s*$/i.test(s)) return false;
    if (lmsLooksLikeProse(s)) return false;
    return /[A-Za-z]\d|[A-Za-z]\^|[=+\-×÷·/^_\\()]/.test(s);
  }

  function lmsRecoverStackedFraction(s) {
    var lines = String(s || '').replace(/\r\n/g, '\n').split('\n').map(function (ln) { return ln.trim(); }).filter(Boolean);
    if (lines.length < 2) return s;
    var prefix = '';
    var math = [];
    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (/^(simplify|find|solve|evaluate|compute|expand|factor)\s*:?\s*$/i.test(ln) && !math.length) {
        prefix = ln.replace(/:?\s*$/, ':');
        continue;
      }
      var pref = ln.match(/^((?:simplify|find|solve|evaluate|compute|expand|factor)\s*:)\s*(.*)$/i);
      if (pref && !math.length) {
        prefix = pref[1].replace(/:?\s*$/, ':');
        if (pref[2]) math.push(pref[2].trim());
        continue;
      }
      math.push(ln);
    }
    if (math.length === 2 && lmsLooksLikeMathLine(math[0]) && lmsLooksLikeMathLine(math[1]) && math[0].indexOf('\\frac') < 0) {
      var frac = '\\frac{' + math[0] + '}{' + math[1] + '}';
      return prefix ? (prefix + ' ' + frac) : frac;
    }
    return s;
  }

  function lmsPromoteLogUnderscore(s) {
    // log_a 8 / flattened log2 x → \log_{a} 8 / \log_{2} x.
    // Never rematch already-TeX "\log" (that doubles \).
    return lmsMapOutsideMath(String(s || ''), function (chunk) {
      var out = chunk.replace(
        /(^|[^\\A-Za-z0-9_])(log|ln)\s*_\{?([A-Za-z0-9]+)\}?/gi,
        function (_m, pre, fn, base) {
          var cmd = String(fn).toLowerCase() === 'ln' ? '\\ln' : '\\log';
          return pre + cmd + '_{' + base + '}';
        }
      );
      // PDF text layers often flatten log₂x to "log2 x".
      return out.replace(
        /(^|[^\\A-Za-z0-9_])(log|ln)(\d+)\b/gi,
        function (_m, pre, fn, base) {
          var cmd = String(fn).toLowerCase() === 'ln' ? '\\ln' : '\\log';
          return pre + cmd + '_{' + base + '}';
        }
      );
    });
  }

  function lmsPromoteSlashFractions(s) {
    /**
     * Turn printable slash fractions into \\frac{..}{..} so MathJax draws a
     * horizontal bar. Skips mixed percents like "16 2/3%".
     */
    if (lmsIsMixedPercent(s) || lmsIsPlainPercent(s)) return s;
    return lmsMapOutsideMath(String(s || ''), function (chunk) {
      if (!chunk || chunk.indexOf('/') < 0) return chunk;
      if (/\d+\s+\d+\s*\/\s*\d+\s*%/.test(chunk) || /^\s*\d+\s*\/\s*\d+\s*%/.test(chunk)) {
        return chunk;
      }
      var out = chunk;
      // (num)/(den)
      out = out.replace(/\(([^()]{1,80})\)\s*\/\s*\(([^()]{1,80})\)/g, function (m, a, b) {
        if (/%/.test(m)) return m;
        return '\\frac{' + String(a).trim() + '}{' + String(b).trim() + '}';
      });
      // atom/(den)  e.g. 4y/(y^{2}-1)
      out = out.replace(
        /((?:-?\d*[A-Za-z](?:\^\{[^}]+\}|\^[A-Za-z0-9]+|\d+)*|-?\d+(?:\.\d+)?))\s*\/\s*\(([^()]{1,80})\)/g,
        function (m, a, b) {
          if (/%/.test(m)) return m;
          return '\\frac{' + String(a).trim() + '}{' + String(b).trim() + '}';
        }
      );
      // Simple n/m (not percent): 3/2
      out = out.replace(/(^|[^0-9A-Za-z./])(\d+)\s*\/\s*(\d+)(?!\s*%)(?![0-9A-Za-z])/g, function (_m, pre, n, d) {
        return pre + '\\frac{' + n + '}{' + d + '}';
      });
      return out;
    });
  }

  function lmsPromoteInlineMathNotation(s) {
    var t = lmsPromoteLogUnderscore(s);
    t = lmsPromoteSlashFractions(t);
    return t;
  }

  var _MATH_WORD_RE = /^(log|ln|sin|cos|tan|sec|csc|cot|lim|max|min|frac|sqrt|cdot|simplify|left|right|text|over|times)$/i;
  var _FRAC_RE = /\\frac\{(?:[^{}]|\{[^{}]*\})*\}\{(?:[^{}]|\{[^{}]*\})*\}/g;
  // Allow letter exponents (a^x) as well as digit / braced powers (a^2, a^{3/2}).
  // Number bases may carry a power too (3^4, 2^{5}): without it "3^4 = 81" split into
  // "3^" + math "4 = 81" (DIL review).
  var _ALG_TERM = '(?:-?\\d*(?:[A-Za-z](?:\\^\\{[^}]+\\}|\\^[A-Za-z0-9]+|\\d+)*)+|-?\\d+(?:\\^\\{[^}]+\\}|\\^-?\\d+)?)';
  var _ALG_ISLAND_RE = new RegExp(_ALG_TERM + '(?:\\s*[+\\-×÷=]\\s*' + _ALG_TERM + ')+', 'g');
  // Letter or number base (x^2, 2^{4}): a lone number power was left as a raw "2^{4}".
  // Never inside a LaTeX argument ("\frac{..}{2^{2}}", "\sqrt[3]{8^{2}}"): a $ there breaks the TeX.
  var _POWER_ISLAND_RE = /(?:[A-Za-z](?:\d+)?(?:\^\{[^}]+\}|\^[A-Za-z0-9]+)|(?<![{\w^.])\d+(?:\^\{[^}]+\}|\^[A-Za-z0-9]+)(?![^{]*\}))(?:\s*=\s*[A-Za-z0-9]+)?/g;
  // Parenthesized bases with a trailing power: (a+b)^{2}, (3x-2)^2.
  // Letter-only _POWER_ISLAND_RE misses these and left raw "^{2}" in quiz stems.
  var _PAREN_POWER_ISLAND_RE = /\([^()]{0,40}\)\s*\^\s*(?:\{[^{}]+\}|-?\d+|[A-Za-z])/g;
  var _LOG_EQ_RE = /\\log(?:_\{[^}]+\}|_[A-Za-z0-9]+)?(?:\s*\([^)]*\)|\s+[0-9A-Za-z]+)(?:\s*=\s*(?:\\frac\{[^{}]+\}\{[^{}]+\}|[A-Za-z0-9\\^{}_+\-/]+))?/g;
  var _LOG_CALL_RE = /\\log(?:_\{[^}]+\}|_[A-Za-z0-9]+)?\s*\([^)]{0,60}\)/g;
  var _TIMES_PAIR_RE = /(\d+(?:\.\d+)?)\s*(?:\\times|×)\s*(\d+(?:\.\d+)?)/g;
  // A plain English connective ("or", "and", ...) sitting between two math
  // bits - e.g. "x = 3 or x = -3". Must not be wrapped as one math span.
  var _MATH_CONNECTIVE_RE = /[0-9A-Za-z)}\]]\s+(?:or|and|nor|where|when|then)\s+[-(\\0-9A-Za-z]/i;
  var _EXAM_WORDS = [
    'factorization', 'factorisation', 'polynomials', 'polynomial',
    'expressions', 'expression', 'statements', 'statement',
    'coefficients', 'coefficient', 'identities', 'identity',
    'equations', 'equation', 'fractions', 'fraction', 'decimals',
    'decimal', 'integers', 'integer', 'numbers', 'number',
    'incorrect', 'correct', 'following', 'repeating', 'terminating',
    'irrational', 'rational', 'quadratic', 'standard', 'simplify',
    'simplified', 'evaluate', 'compute', 'expand', 'factor',
    'degree', 'product', 'difference', 'quotient', 'remainder',
    'equivalent', 'positive', 'negative', 'greatest', 'greater',
    'choose', 'select', 'between', 'without', 'linear', 'cubic',
    'prime', 'composite', 'complex', 'constant', 'variable',
    'which', 'what', 'where', 'when', 'this', 'that', 'these',
    'those', 'each', 'both', 'only', 'also', 'true', 'false',
    'none', 'find', 'solve', 'given', 'below', 'above', 'after',
    'before', 'over', 'under', 'into', 'onto', 'from', 'with',
    'than', 'then', 'such', 'must', 'does', 'have', 'has',
    'was', 'were', 'are', 'the', 'and', 'for', 'not', 'its',
    'of', 'is', 'in', 'or', 'an', 'to', 'if'
  ].sort(function (a, b) { return b.length - a.length || (a < b ? -1 : 1); });

  function lmsUnsquashEnglish(s) {
    return String(s || '').replace(/[A-Za-z]{10,}/g, function (blob) {
      var lower = blob.toLowerCase();
      var parts = [];
      var i = 0;
      while (i < lower.length) {
        var matched = null;
        for (var w = 0; w < _EXAM_WORDS.length; w++) {
          var word = _EXAM_WORDS[w];
          if (lower.slice(i, i + word.length) === word) {
            matched = word;
            break;
          }
        }
        if (!matched) {
          var rest = blob.slice(i);
          return parts.length ? parts.join(' ') + ' ' + rest : blob;
        }
        parts.push(blob.slice(i, i + matched.length));
        i += matched.length;
      }
      return parts.join(' ');
    }).replace(/([A-Za-z]{4,})(\d)/g, '$1 $2');
  }

  function lmsUnwrapOuterMathIfProse(s) {
    s = String(s || '').trim();
    var inner = null;
    if (s.indexOf('\\(') === 0 && s.slice(-2) === '\\)' && s.length > 4) inner = s.slice(2, -2).trim();
    else if (s.indexOf('\\[') === 0 && s.slice(-2) === '\\]' && s.length > 4) inner = s.slice(2, -2).trim();
    else if (s.indexOf('$$') === 0 && s.slice(-2) === '$$' && s.length > 4) inner = s.slice(2, -2).trim();
    else if (s.charAt(0) === '$' && s.charAt(s.length - 1) === '$' && s.length > 2 && s.indexOf('$$') !== 0) {
      inner = s.slice(1, -1).trim();
    }
    if (inner == null) return s;
    var expanded = lmsUnsquashEnglish(inner);
    return lmsLooksLikeProse(expanded) ? expanded : s;
  }

  function lmsNormalizeMixedPercents(s) {
    s = String(s || '');
    var fracs = {
      '½': '1/2', '⅓': '1/3', '⅔': '2/3', '¼': '1/4', '¾': '3/4',
      '⅕': '1/5', '⅖': '2/5', '⅗': '3/5', '⅘': '4/5',
      '⅙': '1/6', '⅚': '5/6', '⅛': '1/8', '⅜': '3/8', '⅝': '5/8', '⅞': '7/8'
    };
    Object.keys(fracs).forEach(function (g) {
      s = s.split(g).join(' ' + fracs[g]);
    });
    s = s.replace(/\\%/g, '%');
    s = s.replace(/\\(?:mathrm|text|textrm|mathsf)\s*\{([^{}]+)\}/g, '$1');
    s = s.replace(/(\d+)\s*\\(?:t|d|c)?frac\s*\{(\d+)\}\s*\{(\d+)\}\s*%/g, '$1 $2/$3%');
    s = s.replace(/(\d+)\s+(\d+)\s+(\d+)\s*%/g, '$1 $2/$3%');
    s = s.replace(/(^|[^\d/])(\d{2,})\/(\d+)\s*%/g, function (_m, pre, left, den) {
      var denI = parseInt(den, 10);
      if (!denI) return _m;
      for (var digits = 1; digits <= 2; digits++) {
        if (left.length <= digits) continue;
        var whole = left.slice(0, -digits);
        var num = left.slice(-digits);
        var numI = parseInt(num, 10);
        if (!whole || whole.charAt(0) === '0' || !numI) continue;
        if (numI < denI) return pre + whole + ' ' + num + '/' + den + '%';
      }
      return _m;
    });
    return s.replace(/[ \t]+/g, ' ').trim();
  }

  function lmsNormalizePlainEllipsis(s) {
    s = String(s || '');
    s = s.replace(/\\(?:ldots|cdots|dots)\b/g, '...');
    s = s.replace(/…/g, '...');
    s = s.replace(/(\d)\.\.\.(?=\s|$|[^\d.])/g, '$1 ...');
    s = s.replace(/(?:\.\.\.\s*){2,}/g, '... ');
    return s.replace(/[ \t]+/g, ' ').trim();
  }

  function lmsStripEnglishDollarSpans(s) {
    return String(s || '').replace(/\$(?!\$)([A-Za-z][A-Za-z]*(?:\s*-\s*[A-Za-z]+)+)\$/g, function (m, inner) {
      if (/[0-9\\^=_+]/.test(inner)) return m;
      return inner.replace(/\s*-\s*/g, '-');
    });
  }

  function lmsNormalizeLatexSpacing(s) {
    s = String(s || '');
    s = s.replace(/\\,/g, ' ');
    s = s.replace(/\\;/g, ' ');
    s = s.replace(/\\:/g, ' ');
    s = s.replace(/\\!/g, '');
    s = s.replace(/\\quad\b/g, ' ');
    s = s.replace(/\\qquad\b/g, '  ');
    s = s.replace(/~/g, ' ');
    s = s.replace(/,\s+/g, ', ');
    return s.replace(/[ \t]{2,}/g, ' ').trim();
  }

  function lmsNormalizeTexSetBraces(s) {
    s = String(s || '');
    if (s.indexOf('\\{') === -1 && s.indexOf('\\}') === -1) return s;
    var out = '';
    var i = 0;
    while (i < s.length) {
      if (s.slice(i, i + 2) === '\\(' || s.slice(i, i + 2) === '\\[') {
        var close = s.slice(i, i + 2) === '\\(' ? '\\)' : '\\]';
        var end = s.indexOf(close, i + 2);
        if (end < 0) {
          out += s.slice(i).replace(/\\\{/g, '{').replace(/\\\}/g, '}');
          break;
        }
        out += s.slice(i, end + 2);
        i = end + 2;
        continue;
      }
      if (s.charAt(i) === '$') {
        var endD = s.indexOf('$', i + 1);
        if (endD < 0) {
          out += s.slice(i).replace(/\\\{/g, '{').replace(/\\\}/g, '}');
          break;
        }
        out += s.slice(i, endD + 1);
        i = endD + 1;
        continue;
      }
      var next = s.length;
      var a = s.indexOf('\\(', i);
      var b = s.indexOf('\\[', i);
      var c = s.indexOf('$', i);
      [a, b, c].forEach(function (p) { if (p >= 0 && p < next) next = p; });
      out += s.slice(i, next).replace(/\\\{/g, '{').replace(/\\\}/g, '}');
      i = next;
    }
    return out;
  }

  function lmsCompactMathKey(s) {
    return String(s || '')
      .replace(/\\\(|\\\)|\\\[|\\\]|\$+/g, '')
      .replace(/\\(?:,|;|:|!|quad|qquad)\b|~/g, '')
      .replace(/\s+/g, '');
  }

  function lmsFirstHalfMatchingCompact(chunk, target) {
    if (!chunk || !target) return '';
    var acc = '';
    for (var i = 0; i < chunk.length; i++) {
      acc += chunk.charAt(i);
      if (lmsCompactMathKey(acc) === target) {
        var result = acc.replace(/[,\s]+$/, '').trim();
        var openInline = (result.match(/\\\(/g) || []).length;
        var closeInline = (result.match(/\\\)/g) || []).length;
        if (openInline > closeInline) result += '\\)';
        var openDisplay = (result.match(/\\\[/g) || []).length;
        var closeDisplay = (result.match(/\\\]/g) || []).length;
        if (openDisplay > closeDisplay) result += '\\]';
        var dollars = (result.match(/\$/g) || []).length;
        if (dollars % 2 === 1) result += '$';
        return result;
      }
    }
    return '';
  }

  function lmsDedupeSelfRepeatedChunk(chunk) {
    var compact = lmsCompactMathKey(chunk);
    var n = compact.length;
    if (n < 6 || compact.indexOf('=') === -1) return chunk;
    function tryHalf(half) {
      if (half < 3 || half * 2 > n) return '';
      if (compact.slice(0, half) !== compact.slice(half, half * 2)) return '';
      if (compact.slice(0, half).indexOf('=') === -1) return '';
      if (half * 2 !== n && compact.slice(half * 2)) return '';
      return lmsFirstHalfMatchingCompact(chunk, compact.slice(0, half));
    }
    if (n % 2 === 0) {
      var exact = tryHalf(n / 2);
      if (exact) return exact;
    }
    for (var half = Math.max(3, Math.floor(n / 2) - 8); half <= Math.floor(n / 2) + 8; half++) {
      var got = tryHalf(half);
      if (got) return got;
    }
    return chunk;
  }

  function lmsDedupeRepeatedMath(s) {
    s = String(s || '').trim();
    if ((s.match(/=/g) || []).length < 2) return s;
    var m = s.match(/^(.*\?)\s*([\s\S]+)$/);
    if (m) {
      var deduped = lmsDedupeSelfRepeatedChunk(m[2].trim());
      if (deduped !== m[2].trim()) return (m[1] + ' ' + deduped).trim();
      return s;
    }
    return lmsDedupeSelfRepeatedChunk(s);
  }

  function lmsIsMixedPercent(s) {
    return /^\s*\d+(?:\s+\d+\s*\/\s*\d+)?\s*%?\s*$/.test(s) || /^\s*\d+\s*\/\s*\d+\s*%?\s*$/.test(s);
  }

  function lmsIsPlainPercent(s) {
    return /^\s*\d+(?:\s+\d+\s*\/\s*\d+)?\s*%\s*$/.test(String(s || ''));
  }

  // Urdu / Arabic-script words. DIL 17-11-2026: an Urdu tutor reply has no Latin
  // words, so it was not "prose" and the WHOLE reply was wrapped as one math span -
  // MathJax dropped every space and the bubble scrolled sideways.
  var _ARABIC_WORD_RE = /[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]{2,}/g;
  var _ARABIC_CHAR_RE = /[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]/;
  function lmsHasArabicScript(s) { return _ARABIC_CHAR_RE.test(String(s || '')); }
  function lmsIsRtlText(s) {
    s = String(s || '');
    var ar = (s.match(/[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]/g) || []).length;
    var lat = (s.replace(/\\[A-Za-z]+/g, '').match(/[A-Za-z]/g) || []).length;
    return ar >= 3 && ar > lat;
  }
  global.lmsIsRtlText = lmsIsRtlText;

  /** Math spans must never hold Urdu words: unwrap those spans back to text. */
  function lmsUnwrapArabicMath(s) {
    return String(s || '').replace(/\$\$([\s\S]*?)\$\$|\\\[([\s\S]*?)\\\]|\\\(([\s\S]*?)\\\)|\$([^$\n]+)\$/g, function (m, a, b, c, d) {
      var body = a != null ? a : (b != null ? b : (c != null ? c : d));
      if (!_ARABIC_CHAR_RE.test(body || '')) return m;
      return String(body).replace(/\\text\{([^{}]*)\}/g, '$1');
    });
  }

  function lmsLooksLikeProse(s) {
    var words = lmsUnsquashEnglish(String(s || '')).match(/[A-Za-z]{4,}/g) || [];
    var real = words.filter(function (w) { return !_MATH_WORD_RE.test(w); });
    var arabic = String(s || '').match(_ARABIC_WORD_RE) || [];
    return real.length + arabic.length >= 3 || arabic.length >= 1;
  }

  function lmsLooksLikeMixedTextAndMath(s) {
    s = lmsUnsquashEnglish(String(s || '').trim());
    if (!s) return false;
    var words = s.match(/[A-Za-z]{4,}/g) || [];
    var real = words.filter(function (w) { return !_MATH_WORD_RE.test(w); });
    if (!real.length) return false;
    return /[A-Za-z]\s*\^\{?|[A-Za-z]\d|\\(frac|sqrt|pm|times|cdot)\b|[=+\-]\s*-?\d|\d\s*[=+\-]/.test(s);
  }

  function lmsStripMathDelims(s) {
    return String(s || '').replace(/\\\(|\\\)|\\\[|\\\]/g, '');
  }

  function lmsReadBraceGroup(s, start) {
    var depth = 0;
    var i = start;
    var n = s.length;
    while (i < n) {
      if (s.charAt(i) === '\\' && i + 1 < n) { i += 2; continue; }
      if (s.charAt(i) === '{') depth++;
      else if (s.charAt(i) === '}') {
        depth--;
        if (depth === 0) return { inner: s.slice(start + 1, i), next: i + 1 };
      }
      i++;
    }
    return { inner: s.slice(start + 1), next: n };
  }

  function lmsStripInnerMathDelims(s) {
    // Brace-walk \frac args so nested \( \) cannot leak as red KaTeX errors.
    s = String(s || '');
    var out = '';
    var i = 0;
    while (i < s.length) {
      if (s.slice(i, i + 5) === '\\frac') {
        var j = i + 5;
        while (j < s.length && /\s/.test(s.charAt(j))) j++;
        if (s.charAt(j) === '{') {
          var num = lmsReadBraceGroup(s, j);
          j = num.next;
          while (j < s.length && /\s/.test(s.charAt(j))) j++;
          if (s.charAt(j) === '{') {
            var den = lmsReadBraceGroup(s, j);
            out += '\\frac{' + lmsStripInnerMathDelims(lmsStripMathDelims(num.inner)) + '}{' +
              lmsStripInnerMathDelims(lmsStripMathDelims(den.inner)) + '}';
            i = den.next;
            continue;
          }
        }
      }
      out += s.charAt(i);
      i++;
    }
    return out;
  }

  function lmsEscapePercentInMathBody(s) {
    return String(s || '').replace(/\\%/g, '%').replace(/%/g, '\\%');
  }

  function lmsMapOutsideMath(s, fn) {
    var re = /\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$[^$\n]+\$/g;
    var out = [];
    var last = 0;
    var m;
    while ((m = re.exec(s))) {
      if (m.index > last) out.push(fn(s.slice(last, m.index)));
      out.push(m[0]);
      last = m.index + m[0].length;
    }
    if (last < s.length) out.push(fn(s.slice(last)));
    return out.join('');
  }

  function lmsEnglishTimesToTex(s) {
    // PDF/LLM often writes the English word "times" as ×. Inside MathJax that
    // becomes italic "times"; turn it into \times before we wrap/typeset.
    var out = String(s || '');
    if (out.indexOf(' times ') < 0) return out;
    if (
      out.indexOf('\\log') < 0 &&
      out.indexOf('log_') < 0 &&
      out.indexOf('log ') < 0 &&
      out.indexOf('\\(') < 0 &&
      out.indexOf('\\[') < 0 &&
      out.indexOf('$') < 0
    ) {
      return out;
    }
    return out.split(' times ').join(' \\times ');
  }

  function lmsNormalizeLogSubscripts(s) {
    // \log_5(x) / \log_a(x) → \log_{5}(x) / \log_{a}(x) so MathJax never
    // misreads the subscript token before a paren.
    var out = String(s || '');
    out = out.replace(/\\log_(\d+)/g, '\\log_{$1}');
    out = out.replace(/\\log_([A-Za-z])(?![A-Za-z{])/g, '\\log_{$1}');
    return out;
  }

  function lmsInlineParenToDollar(s) {
    // Prefer $...$ for single-line inline math. Mixed prose stems with only
    // \(...\) have been observed left as raw TeX in the quiz preview while
    // neighboring $ / short option spans typeset fine.
    return String(s || '').replace(/\\\(([\s\S]*?)\\\)/g, function (_m, inner) {
      if (!inner || inner.indexOf('\n') >= 0 || inner.indexOf('\\\\') >= 0) return _m;
      if (inner.indexOf('$') >= 0) return _m;
      return '$' + inner + '$';
    });
  }

  function lmsJoinTimesBetweenMath(s) {
    // "\(a\) \times \(b\)" → one span so \times typesets (not raw text).
    var out = String(s || '');
    // Wrap-islands can leave exponents outside: \(...b\)^2 → \(...b^2\)
    out = out.replace(/\\\)(\^(?:\{[^}]+\}|[0-9]+))/g, '$1\\)');
    out = out.replace(/\\\](\^(?:\{[^}]+\}|[0-9]+))/g, '$1\\]');
    out = out.replace(/\\\)\s*(?:\\times|×)\s*\\\(/g, ' \\times ');
    out = out.replace(/\\\]\s*(?:\\times|×)\s*\\\[/g, ' \\times ');
    // Same join for $...$ \times $...$ (otherwise \times stays raw between spans).
    out = out.replace(/\$\s*(?:\\times|×)\s*\$/g, ' \\times ');
    // Bare \times left between math-ish tokens → wrap locally
    out = lmsMapOutsideMath(out, function (chunk) {
      return chunk.replace(
        /([A-Za-z0-9)}\]])\s*(?:\\times|×)\s*([A-Za-z0-9(\\])/g,
        function (_m, a, b) {
          return a + ' \\(\\times\\) ' + b;
        }
      );
    });
    return out;
  }

  function lmsWrapMathChunk(m, inline) {
    if (/^\\[\(\[]/.test(m) || /^\$/.test(m) || lmsIsMixedPercent(m)) return m;
    var inner = lmsEscapePercentInMathBody(m);
    if (!inline && /\\frac/.test(inner)) return '\\[' + inner + '\\]';
    return '\\(' + inner + '\\)';
  }

  function lmsWrapMathIslands(s, inline) {
    return lmsMapOutsideMath(s, function (chunk) {
      if (!chunk) return chunk;
      // Equations with log / times before bare \frac so "log_a 8 = 3/2"
      // stays one math span (horizontal frac + subscript base).
      chunk = chunk.replace(_LOG_EQ_RE, function (m) { return lmsWrapMathChunk(m, true); });
      chunk = chunk.replace(_LOG_CALL_RE, function (m) { return lmsWrapMathChunk(m, true); });
      chunk = chunk.replace(_TIMES_PAIR_RE, function (m, a, b) {
        return lmsWrapMathChunk(a + ' \\times ' + b, true);
      });
      chunk = lmsMapOutsideMath(chunk, function (c) {
        return c.replace(_FRAC_RE, function (m) { return lmsWrapMathChunk(m, inline); });
      });
      chunk = lmsMapOutsideMath(chunk, function (c) {
        return c.replace(_PAREN_POWER_ISLAND_RE, function (m) { return lmsWrapMathChunk(m, true); });
      });
      chunk = lmsMapOutsideMath(chunk, function (c) {
        return c.replace(_ALG_ISLAND_RE, function (m) { return lmsWrapMathChunk(m, true); });
      });
      return lmsMapOutsideMath(chunk, function (c) {
        return c.replace(_POWER_ISLAND_RE, function (m) { return lmsWrapMathChunk(m, true); });
      });
    });
  }

  // Some LLM structured-output round trips mis-escape a literal backslash
  // before a LaTeX command as a JSON control-character escape - e.g. the
  // model writes \frac{1}{2} inside a JSON string field, but a spec-
  // compliant JSON parser reads "\f" as U+000C (form feed), eating the
  // backslash and the f: \frac -> "\x0Crac". Mirrors math_text.py's
  // _recover_eaten_backslash_commands (found live via E2E testing an
  // AI-generated diagnostic variant question).
  // Longest-first pairs (same as math_text.recover_eaten_backslash_commands).
  var _EATEN_BACKSLASH_COMMANDS = [
    ['\x08egin', '\\begin'],
    ['\x08iggl', '\\biggl'],
    ['\x08iggr', '\\biggr'],
    ['\x08igl', '\\bigl'],
    ['\x08igr', '\\bigr'],
    ['\x08igg', '\\bigg'],
    ['\x08ig', '\\big'],
    ['\x08eta', '\\beta'],
    ['\x0Crac', '\\frac'],
    ['\x09imes', '\\times'],
    ['\x09heta', '\\theta'],
    ['\x09ext', '\\text'],
    ['\x0Bec', '\\vec']
  ];
  function lmsRecoverEatenBackslashCommands(s) {
    if (!s || !/[\x08\x09\x0B\x0C]/.test(s)) return s;
    var out = s;
    for (var i = 0; i < _EATEN_BACKSLASH_COMMANDS.length; i++) {
      out = out.split(_EATEN_BACKSLASH_COMMANDS[i][0]).join(_EATEN_BACKSLASH_COMMANDS[i][1]);
    }
    return out;
  }

  function lmsRecoverLatex(s) {
    // Repair BEFORE trim(): String.trim() treats a form-feed/tab artifact
    // at the very start/end as whitespace and would delete the very
    // character the repair needs to see.
    var t = lmsRecoverEatenBackslashCommands(String(s || '')).trim();
    if (!t) return '';
    // Superscripts BEFORE NFKC: NFKC turns "3⁴" into "34", so a tutor reply
    // "3⁴ = 81" rendered as thirty-four (DIL review). Letters were rescued later
    // by lmsImplicitExponents (x2 -> x^{2}); number bases were not.
    t = lmsUnicodeSupersToLatex(t);
    if (t.normalize) t = t.normalize('NFKC');
    t = lmsUnwrapOuterMathIfProse(t);
    t = lmsUnsquashEnglish(t);
    t = t.replace(/−/g, '-');
    t = lmsImplicitExponents(t);
    t = lmsRecoverStackedFraction(t);
    // Only promote plain log_a / slash forms outside existing math delims.
    if (!/\\\(|\\\[|\$\$/.test(t)) {
      t = lmsPromoteInlineMathNotation(t);
    } else {
      t = lmsMapOutsideMath(t, function (chunk) {
        return lmsPromoteInlineMathNotation(chunk);
      });
    }
    t = lmsStripInnerMathDelims(t);
    t = lmsStripEnglishDollarSpans(t);
    t = lmsNormalizeMixedPercents(t);
    t = lmsNormalizePlainEllipsis(t);
    t = lmsNormalizeLatexSpacing(t);
    t = lmsNormalizeTexSetBraces(t);
    t = lmsDedupeRepeatedMath(t);
    t = t.replace(/([0-9√π∞°}%])([A-Za-z]{3,})/g, '$1 $2');
    t = t.replace(/(\})([A-Za-z]{3,})/g, '$1 $2');
    return t.replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
  }

  function lmsLooksLikeMathExpression(str) {
    var s = String(str || '').trim();
    if (!s || s.length > 220) return false;
    if (lmsLooksLikeProse(s)) return false;
    if (lmsLooksLikeRawLatex(s) || /\\(dots|ldots|cdots)\b/.test(s) || /\^\{/.test(s) || /\\frac/.test(s)) return true;
    var words = s.match(/[A-Za-z]{4,}/g) || [];
    if (words.length && !words.every(function (w) { return _MATH_WORD_RE.test(w); })) return false;
    return /[a-zA-Z0-9]\^|\^{|[_^]|[=+\-*]|\\[a-zA-Z]+|[A-Za-z]\d/.test(s) || /\blog\b|\bsin\b|\bcos\b/.test(s);
  }

  function lmsMathAlreadyInStem(stem, math) {
    function compact(s) {
      return lmsCompactMathKey(s);
    }
    var key = compact(math);
    if (!key) return true;
    var hay = compact(stem);
    if (hay.indexOf(key) !== -1) return true;
    var flat = key.replace(/\^\{([^{}]+)\}/g, '^$1');
    return flat !== key && hay.indexOf(flat) !== -1;
  }

  function lmsMergeProseAndMath(text, latex) {
    var t = String(text || '').trim();
    var l = String(latex || '').trim();
    if (!l) return t;
    if (!t) return l;
    if (lmsLooksLikeProse(l)) return t;
    if (lmsMathAlreadyInStem(t, l)) return t;
    var stemLike = lmsLooksLikeProse(t) || /^(simplify|find|solve|evaluate|compute|expand|factor)\s*:?\s*$/i.test(t) || /[:?]\s*$/.test(t);
    if (stemLike) return (t + ' ' + l).trim();
    if (/\\frac|\^\{|\^/.test(l)) return l;
    return t || l;
  }

  var _TEXT_MODE_ESCAPES = {
    '\\': '\\textbackslash{}', '{': '\\{', '}': '\\}', '#': '\\#', '%': '\\%',
    '&': '\\&', '$': '\\$', '_': '\\_', '^': '\\^{}'
  };
  /** Plain words → safe inside \text{...}. One pass: escaping "\" first and braces second
   *  re-escaped the braces of "\textbackslash{}" and corrupted the text a little more on every save. */
  function lmsEscapeTextMode(s) {
    return String(s || '').replace(/[\\{}#%&$_^]/g, function (ch) { return _TEXT_MODE_ESCAPES[ch]; });
  }
  global.lmsEscapeTextMode = lmsEscapeTextMode;

  var _TEXT_MODE_NAMED = {
    textbackslash: '\\', textasciicircum: '^', textasciitilde: '~',
    lbrack: '[', rbrack: ']', lbrace: '{', rbrace: '}'
  };
  /** The reverse, also in one pass. The math editor writes "[" as \lbrack and "{" as \lbrace. */
  function lmsUnescapeTextMode(s) {
    // The editor puts one space after a command word whether it is a separator ("\lbrack note") or real
    // text ("\rbrack One"). After an opening bracket it is a separator; after a closing one it is kept.
    return String(s || '').replace(
      /\\(textbackslash|textasciicircum|textasciitilde|lbrack|lbrace)(?![A-Za-z])(?:\{\}|\s)?|\\(rbrack|rbrace)(?![A-Za-z])(?:\{\})?|\\\^\{\}|\\([{}#%&_])/g,
      function (m, named, bracket, single) {
        if (named || bracket) return _TEXT_MODE_NAMED[named || bracket];
        return single || '^';
      }
    );
  }

  /** Math-editor (MathLive) LaTeX → stored quiz text: words as plain prose, math in $...$.
   *  "\text{Simplify }563.71\times10^{-3}" → "Simplify $563.71\times10^{-3}$".
   *  Keeping the words outside math lets long questions wrap and keeps their spaces. */
  function lmsMathliveToStorage(latex) {
    latex = String(latex || '').trim();
    // A field whose default mode is text hands its whole value back as "$ ... $": unwrap that one pair.
    var outer = latex.match(/^\$\s*([^$]*?)\s*\$$/);
    if (outer) latex = outer[1];
    if (!latex) return '';
    // Anything else that already carries delimiters is in stored form; leave it alone.
    if (/^\\\(|^\\\[/.test(latex) || /(^|[^\\])\$/.test(latex)) return latex;
    var parts = [];   // { text: bool, value: string }
    var math = '';
    var i = 0;
    var m;
    function flushMath() {
      // The editor writes "\neq1", "\times10", "\frac58": give the command its space back so
      // nothing downstream reads the digit as part of the command.
      var m2 = math.trim().replace(/(\\[A-Za-z]+)(?=\d)/g, '$1 ');
      if (m2) parts.push({ text: false, value: m2 });
      math = '';
    }
    function skipGroup(from) {
      // index just past the brace group opening at `from`
      var k = from;
      var depth = 0;
      while (k < latex.length) {
        var c = latex.charAt(k);
        if (c === '\\') { k += 2; continue; }
        if (c === '{') depth++;
        else if (c === '}') { depth--; if (depth === 0) return k + 1; }
        k++;
      }
      return latex.length;
    }
    while (i < latex.length) {
      var ch = latex.charAt(i);
      if (ch === '\\') {
        m = /^\\(?:text|textrm|textnormal|mbox)\s*\{/.exec(latex.slice(i));
        if (m) {
          var close = skipGroup(i + m[0].length - 1);
          flushMath();
          parts.push({ text: true, value: lmsUnescapeTextMode(latex.slice(i + m[0].length, close - 1)) });
          i = close;
          continue;
        }
        // any other command is copied whole so its braces are not mistaken for a text block
        m = /^\\(?:[a-zA-Z]+|[\s\S])/.exec(latex.slice(i));
        math += m[0];
        i += m[0].length;
        continue;
      }
      if (ch === '{') {
        var past = skipGroup(i);
        math += latex.slice(i, past);
        i = past;
        continue;
      }
      math += ch;
      i++;
    }
    flushMath();
    // A word typed in math mode just before the box switched to text ("None" + " of these",
    // "5/8edited" + " and ...") belongs with the words, not in the math.
    for (var pi = 0; pi < parts.length - 1; pi++) {
      if (parts[pi].text || !parts[pi + 1].text || !/^\s/.test(parts[pi + 1].value)) continue;
      var tail = parts[pi].value.match(/^([\s\S]*?)([A-Za-z]{2,})$/);
      if (!tail || /[A-Za-z\\]$/.test(tail[1]) || _MATH_FUNCTION_WORDS.test(tail[2])) continue;
      parts[pi].value = tail[1].trim();
      parts[pi + 1].value = (parts[pi].value ? ' ' : '') + tail[2] + parts[pi + 1].value;
    }
    parts = parts.filter(function (p) { return p.text || p.value; });
    if (!parts.some(function (p) { return p.text && p.value.trim(); })) {
      var onlyMath = parts.filter(function (p) { return !p.text; }).map(function (p) { return p.value; }).join(' ');
      return '$' + (onlyMath || latex) + '$';
    }
    var out = '';
    var lastWasMath = false;
    parts.forEach(function (p) {
      if (p.text) {
        if (lastWasMath && p.value && !/^[\s?.!,;:)\]]/.test(p.value)) out += ' ';
        out += p.value;
        lastWasMath = false;
        return;
      }
      // punctuation typed in math mode after words stays prose: "... of $\log 5$?" not "$?$"
      if (/^[?.!,;:]+$/.test(p.value)) {
        out = out.replace(/\s+$/, '') + p.value;
        lastWasMath = false;
        return;
      }
      if (out && !/[\s(\[]$/.test(out)) out += ' ';
      out += '$' + p.value + '$';
      lastWasMath = true;
    });
    return out.replace(/[ \t]{2,}/g, ' ').trim();
  }
  global.lmsMathliveToStorage = lmsMathliveToStorage;

  /* ---- Typing words into a math box (quiz / diagnostic question editors) ----
     A math box drops spaces and turns letter pairs into symbols ("and" → ∧, "sh" → sinh), so a
     teacher typing "5/8 edited and ..." got "5/8edited∧...". lmsMakeMathFieldWordFriendly()
     switches the box to text mode when words are being typed, and keeps math mode for math. */
  var _MATH_FUNCTION_WORDS = /^(?:sin|cos|tan|sec|csc|cot|sinh|cosh|tanh|arcsin|arccos|arctan|log|ln|lg|lim|exp|max|min|gcd|lcm|det|mod|sqrt|pi|theta|alpha|beta|gamma|delta|lambda|mu|sigma|omega|phi|rho|tau|infty|inf)$/i;

  /** What sits just before the caret: 'start' | 'word' | 'function' | 'operator' | 'operand'. */
  function lmsMathContextBeforeCaret(latexBefore) {
    var b = String(latexBefore || '').replace(/\s+$/, '');
    if (!b) return 'start';
    // Any command with nothing after it (\sin, \pi, \times ...) is waiting for math: "pi r", "sin x".
    if (/\\[A-Za-z]+$/.test(b) || /\\operatorname\{[A-Za-z]+\}$/.test(b)) return 'function';
    if (/[+\-*\/=<>(\[,^_|]$/.test(b)) return 'operator';
    var word = b.match(/(?:^|[^A-Za-z\\])([A-Za-z]{2,})$/);
    if (word) return _MATH_FUNCTION_WORDS.test(word[1]) ? 'function' : 'word';
    return 'operand';
  }
  global.lmsMathContextBeforeCaret = lmsMathContextBeforeCaret;

  function lmsMakeMathFieldWordFriendly(mf) {
    if (!mf || mf._lmsWordFriendly) return;
    mf._lmsWordFriendly = true;
    // English letter pairs must not become symbols; math names (sin, log, pi ...) and symbol
    // shortcuts ("<=", "->") keep working.
    try {
      var shortcuts = mf.inlineShortcuts || {};
      var kept = {};
      Object.keys(shortcuts).forEach(function (k) {
        if (!/^[A-Za-z]+$/.test(k) || _MATH_FUNCTION_WORDS.test(k)) kept[k] = shortcuts[k];
      });
      mf.inlineShortcuts = kept;
    } catch (e) { /* older MathLive builds */ }

    function before() {
      try { return mf.getValue(0, mf.position, 'latex') || ''; } catch (e) {
        try { return mf.getValue('latex') || ''; } catch (e2) { return ''; }
      }
    }
    var pendingSpace = null;   // context in which a space was pressed while still in math mode
    mf.addEventListener('keydown', function (ev) {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      var mode;
      try { mode = mf.mode; } catch (e) { return; }
      if (mode !== 'math') { pendingSpace = null; return; }
      if (ev.key === ' ') {
        var ctx = lmsMathContextBeforeCaret(before());
        // A space after a word means a sentence is being typed: carry on as text (the space is kept).
        if (ctx === 'word') { pendingSpace = null; try { mf.mode = 'text'; } catch (e) {} }
        else pendingSpace = ctx;
        return;
      }
      if (pendingSpace && /^[A-Za-z]$/.test(ev.key)) {
        // number / fraction / bracket, a space, then a letter: words follow ("5/8 edited", "0.75 or").
        // After an operator or a function the letter is a variable ("2 + x", "sin x") and stays math.
        if (pendingSpace === 'operand') {
          try {
            mf.mode = 'text';
            mf.executeCommand(['insert', ' ', { mode: 'text' }]);
          } catch (e) { /* stays math */ }
        }
      }
      if (ev.key.length === 1 || ev.key === 'Backspace') pendingSpace = null;
    }, true);
  }
  global.lmsMakeMathFieldWordFriendly = lmsMakeMathFieldWordFriendly;

  /** Undo a stem saved by the old quiz editor bug, which stored the LaTeX code as text:
   *  "\textbackslash text\textbraceleft What is ...\textbraceright\textbackslash log 5289". */
  function lmsRepairEscapedLatex(s) {
    s = String(s == null ? '' : s);
    if (s.indexOf('\\textbackslash') < 0 || !/\\textbrace(?:left|right)/.test(s)) return s;
    var body = s.trim().replace(/^\$+|\$+$/g, '')
      .replace(/\\textbackslash(?:\{\})?\s?/g, '\\')
      .replace(/\\textbraceleft(?:\{\})?\s?/g, '{')
      .replace(/\\textbraceright(?:\{\})?\s?/g, '}').trim();
    // The editor stored the escaped code inside one outer \text{...}; drop that wrapper.
    var wrapped = /^\\text\s*\{/.exec(body);
    if (wrapped) {
      var depth = 0;
      var end = -1;
      for (var k = wrapped[0].length - 1; k < body.length; k++) {
        var c = body.charAt(k);
        if (c === '\\') { k++; continue; }
        if (c === '{') depth++;
        else if (c === '}' && --depth === 0) { end = k; break; }
      }
      if (end === body.length - 1) body = body.slice(wrapped[0].length, end);
    }
    return lmsMathliveToStorage(body);
  }
  global.lmsRepairEscapedLatex = lmsRepairEscapedLatex;

  function lmsPickDisplayText(text, latex) {
    text = lmsRepairEscapedLatex(text);
    latex = lmsRepairEscapedLatex(latex);
    var t = lmsUnwrapOuterMathIfProse(lmsUnsquashEnglish(lmsStripOptionLabelPrefix(lmsRecoverEatenBackslashCommands(text || ''))));
    var l = lmsUnwrapOuterMathIfProse(lmsUnsquashEnglish(lmsStripOptionLabelPrefix(lmsRecoverEatenBackslashCommands(latex || ''))));
    if (lmsIsBrokenMathBlob(l)) l = '';
    // Prose stem + separate math latex (common after PDF normalize).
    if (t && l && !lmsLooksLikeProse(l) && (lmsLooksLikeProse(t) || /^(simplify|find|solve|evaluate|compute|expand|factor)\s*:?\s*$/i.test(t)) && !lmsMathAlreadyInStem(t, l)) {
      var recoveredL = lmsRecoverLatex(l) || l;
      var recoveredT = lmsRecoverLatex(t) || t;
      return lmsMergeProseAndMath(recoveredT, recoveredL);
    }
    if (lmsLooksLikeProse(t)) return lmsRecoverLatex(t) || t;
    // The stem already holds the latex plus more ("Simplify 563.71 \times ..." vs latex "563.71 \times ..."):
    // showing the latex alone dropped the instruction word.
    if (t && l && lmsMathAlreadyInStem(t, l) && !lmsMathAlreadyInStem(l, t) && /^[A-Za-z]{3,}/.test(t)) {
      return lmsRecoverLatex(t) || t;
    }
    var recovered = lmsRecoverLatex(l || t);
    if (recovered && (/\^\{/.test(recovered) || /\\frac/.test(recovered) || /\\times/.test(recovered)) && !lmsLooksLikeProse(recovered) && !lmsLooksLikeMixedTextAndMath(recovered)) {
      return recovered;
    }
    if (lmsIsLabelOnly(t) && l && !lmsIsLabelOnly(l) && !lmsIsBrokenMathBlob(l)) return lmsRecoverLatex(l) || l;
    if (t && !lmsIsLabelOnly(t)) return lmsRecoverLatex(t) || t;
    return recovered || l || t;
  }

  var _INSTRUCTION_WORDS = 'Simplify|Find|Solve|Evaluate|Compute|Calculate|Expand|Factorize|Factorise|Factor';
  var _INSTRUCTION_BARE_RE = new RegExp('^(' + _INSTRUCTION_WORDS + ')\\s+(.+)$', 'i');
  var _INSTRUCTION_IN_MATH_RE = new RegExp('^(\\$|\\\\\\()\\s*(' + _INSTRUCTION_WORDS + ')(?![A-Za-z])\\s*:?\\s*([\\s\\S]+?)\\s*(\\$|\\\\\\))$', 'i');

  /** True when the text has math in it and no English words (TeX commands and function names aside). */
  function lmsIsPureMathBody(body) {
    body = String(body || '');
    var words = body.replace(/\\[A-Za-z]+/g, ' ').replace(/\b(?:log|ln|sin|cos|tan|sec|csc|cot|lim|max|min)\b/gi, ' ');
    if (/[A-Za-z]{3,}/.test(words)) return false;
    return lmsLooksLikeMathExpression(body) || /\\frac|\^\{|\\times|\\sqrt/.test(body);
  }

  /** "$Simplify 563.71 \times 10^{-3}$" → "Simplify $563.71 \times 10^{-3}$": the instruction word is prose. */
  function lmsLiftInstructionOutOfMath(s) {
    var m = String(s || '').match(_INSTRUCTION_IN_MATH_RE);
    if (!m || (m[1] === '$') !== (m[4] === '$')) return s;
    if (m[3].indexOf('$') >= 0 || /\\\(|\\\)/.test(m[3]) || !lmsIsPureMathBody(m[3])) return s;
    return m[2] + ' $' + m[3] + '$';
  }

  /** Wrap recovered LaTeX so MathJax/KaTeX render exponents and fractions. */
  // A wrapped result is "clean" when no math span holds an English word ("angle
  // $B = angle$ D") and no delimiters are nested ("$\(\log ...$\)").
  function lmsIslandsLookClean(s) {
    if (/\$[^$]*\\\(|\\\([^)]*\$/.test(s)) return false;
    var clean = true;
    String(s || '').replace(/\$([^$]+)\$|\\\(([\s\S]*?)\\\)/g, function (m, a, b) {
      var body = String(a || b || '').replace(/\\[A-Za-z]+/g, ' ');
      (body.match(/[A-Za-z]{3,}/g) || []).forEach(function (w) {
        if (!_MATH_WORD_RE.test(w) && !_FUNC_NAMES[w.toLowerCase()]) clean = false;
      });
      return m;
    });
    return clean;
  }

  // A fill-in blank ("= _________") inside a math span: TeX reads "_" as a subscript and
  // MathJax shows "Missing open brace for subscript". Close the span before the blank.
  var _MATH_SPAN_RE = /\$\$([\s\S]*?)\$\$|\\\[([\s\S]*?)\\\]|\\\(([\s\S]*?)\\\)|\$([^$\n]+)\$/g;
  function lmsPullBlanksOutOfMath(s) {
    s = String(s || '');
    if (!/_{3,}/.test(s)) return s;
    return s.replace(_MATH_SPAN_RE, function (m, dd, br, pr, d) {
      var body = dd != null ? dd : br != null ? br : pr != null ? pr : d;
      if (!/_{3,}/.test(body)) return m;
      var open = dd != null ? '$$' : br != null ? '\\[' : pr != null ? '\\(' : '$';
      var close = dd != null ? '$$' : br != null ? '\\]' : pr != null ? '\\)' : '$';
      return body.split(/(_{3,})/).map(function (part) {
        if (/^_{3,}$/.test(part) || !part.trim()) return part;
        var lead = part.match(/^\s*/)[0], tail = part.match(/\s*$/)[0];
        return lead + open + part.trim() + close + tail;
      }).join('');
    });
  }
  global.lmsPullBlanksOutOfMath = lmsPullBlanksOutOfMath;

  function prepareMathText(text, inline) {
    return lmsPullBlanksOutOfMath(prepareMathTextCore(text, inline));
  }

  function prepareMathTextCore(text, inline) {
    if (text == null) return '';
    // Repair BEFORE trim(): see lmsRecoverLatex for why the order matters.
    var s = lmsRecoverEatenBackslashCommands(String(text)).trim();
    if (!s) return '';
    if (lmsHasArabicScript(s)) {
      // Urdu (or mixed Urdu + maths): always prose. Only the maths islands are typeset
      // ("a³ + b³ کا مطلب" -> "$a^{3} + b^{3}$ کا مطلب"), never the Urdu words.
      var ur = lmsUnicodeSupersToLatex(lmsUnwrapArabicMath(s)).replace(/−/g, '-');
      ur = lmsStripInnerMathDelims(ur);
      ur = ur.replace(/\^\s*(\d{2,})(?![\d.])/g, '^{$1}');
      return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(lmsWrapMathIslands(ur, true)));
    }
    s = lmsUnwrapOuterMathIfProse(lmsUnsquashEnglish(s));
    s = lmsLiftInstructionOutOfMath(s);
    s = lmsStripInnerMathDelims(lmsNormalizeMixedPercents(s));
    s = lmsNormalizeLatexSpacing(lmsNormalizePlainEllipsis(lmsStripEnglishDollarSpans(s)));
    s = lmsNormalizeTexSetBraces(s);
    s = lmsDedupeRepeatedMath(s);
    // Undo accidental double-escaping from older promote/wrap passes.
    s = s.replace(/\\\\+\(/g, '\\(').replace(/\\\\+\)/g, '\\)');
    s = s.replace(/\\\\+\[/g, '\\[').replace(/\\\\+\]/g, '\\]');
    s = s.replace(/\\{2,}(log|ln|frac|times|sqrt|mathrm|text)\b/g, '\\$1');
    s = lmsEnglishTimesToTex(s);
    s = lmsNormalizeLogSubscripts(s);
    // 4^10 -> 4^{10}: TeX raises only the next character, so students saw "4¹0".
    // Same rule as brace_multi_digit_exponents in app/services/quiz/math_text.py.
    s = s.replace(/\^\s*(\d{2,})(?![\d.])/g, '^{$1}');
    // Server question_render is already delimited. Re-promoting \log doubles
    // backslashes into visible \\\( / \\log artifacts. Still join bare \times.
    if (/\\\(|\\\[|\$\$/.test(s) && /\\(?:log|ln|frac|times|sqrt)\b|\^/.test(s)) {
      return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(s));
    }
    s = lmsPromoteInlineMathNotation(s);
    s = lmsEnglishTimesToTex(s);
    s = lmsNormalizeLogSubscripts(s);
    if (lmsIsPlainPercent(s) || lmsIsMixedPercent(s)) return s.replace(/\\%/g, '%');
    if (/\$[\s\S]*\$|\\\(|\\\[|\\begin\{/.test(s)) {
      var withoutDelims = lmsUnsquashEnglish(s.replace(/\\\(|\\\)|\\\[|\\\]|\$+/g, ' '));
      if (lmsLooksLikeProse(withoutDelims)) {
        return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(lmsWrapMathIslands(s, inline)));
      }
      return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(
        lmsMapOutsideMath(s, function (c) { return c; }).replace(/\\\(([\s\S]*?)\\\)/g, function (m, inner) {
          return '\\(' + lmsEscapePercentInMathBody(inner) + '\\)';
        }).replace(/\\\[([\s\S]*?)\\\]/g, function (m, inner) {
          return '\\[' + lmsEscapePercentInMathBody(inner) + '\\]';
        })
      ));
    }
    var recovered = lmsStripInnerMathDelims(lmsRecoverLatex(s) || s);
    var colon = recovered.match(/^((?:Simplify|Find|Solve|Evaluate|Compute|Expand|Factor)\s*:)\s*(.+)$/i);
    if (colon && !lmsLooksLikeProse(colon[2]) && (lmsLooksLikeMathExpression(colon[2]) || /\\frac|\^\{/.test(colon[2]))) {
      var body = colon[2].trim();
      var wrap = (!inline && /\\frac/.test(body)) ? ['\\[', '\\]'] : ['\\(', '\\)'];
      return colon[1] + ' ' + wrap[0] + lmsEscapePercentInMathBody(body) + wrap[1];
    }
    // Same without the colon ("Simplify 563.71 \times 10^{-3}"). Wrapping the whole line as math
    // glued the word to the number in italics ("Simplify563.71"). Only when what follows is pure
    // math, so "Find the value of x^2" is left to the prose rules below.
    var bare = !colon && recovered.match(_INSTRUCTION_BARE_RE);
    if (bare && lmsIsPureMathBody(bare[2])) {
      return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(bare[1] + ' \\(' + lmsEscapePercentInMathBody(bare[2].trim()) + '\\)'));
    }
    if (lmsIsPlainPercent(recovered) || lmsIsMixedPercent(recovered)) return recovered.replace(/\\%/g, '%');
    if (lmsLooksLikeMixedTextAndMath(recovered)) return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(lmsWrapMathIslands(recovered, inline)));
    if (lmsLooksLikeProse(recovered)) return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(lmsWrapMathIslands(recovered, inline)));
    // "x = 3 or x = -3", "a < b and b < c": a plain English connective joins
    // two math bits. Wrapping the whole string makes MathJax eat the spaces
    // and render the word as italic letters ("3orx"). Wrap each bit instead.
    if (_MATH_CONNECTIVE_RE.test(recovered)) {
      return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(lmsWrapMathIslands(recovered, inline)));
    }
    // A short sentence that starts with an English word ("Use log_2 32 = 5.", "So 3^4 = 81.")
    // is prose with math in it: wrapping the whole line typeset the word as italic letters.
    // Only when the islands come out clean - otherwise keep the previous behaviour.
    var lead = recovered.match(/^([A-Za-z]{2,})\s/);
    if (lead && !_MATH_WORD_RE.test(lead[1]) && !_FUNC_NAMES[lead[1].toLowerCase()]) {
      var islands = lmsWrapMathIslands(recovered, inline);
      if (islands !== recovered) {
        var islanded = lmsInlineParenToDollar(lmsJoinTimesBetweenMath(islands));
        if (lmsIslandsLookClean(islanded)) return islanded;
      }
    }
    if (lmsLooksLikeRawLatex(recovered) || lmsLooksLikeMathExpression(recovered) || /\\frac|\^\{/.test(recovered)) {
      var math = lmsEscapePercentInMathBody(recovered);
      if (!inline && /\\frac/.test(math)) return lmsJoinTimesBetweenMath('\\[' + math + '\\]');
      return lmsInlineParenToDollar(lmsJoinTimesBetweenMath('\\(' + math + '\\)'));
    }
    return lmsInlineParenToDollar(lmsJoinTimesBetweenMath(recovered));
  }
  global.lmsPrepareMathText = prepareMathText;
  global.lmsPickDisplayText = lmsPickDisplayText;
  global.lmsRecoverLatex = lmsRecoverLatex;

  function optionText(opt) {
    if (!opt) return '';
    return lmsPickDisplayText(opt.text, opt.latex);
  }
  global.lmsOptionText = optionText;

  function questionText(q) {
    if (!q) return '';
    return lmsPickDisplayText(q.question_text, q.question_latex);
  }
  global.lmsQuestionText = questionText;

  /** Graphs / diagrams printed with a question (cut out of the quiz PDF). */
  function questionFigures(q, removable) {
    var figures = (q && Array.isArray(q.figures)) ? q.figures : [];
    return figures.map(function (f) {
      var url = String((f && f.url) || '');
      if (!/^\/api\/lms\/question-figures\/[0-9a-f]{32}\.png$/.test(url)) return '';
      return '<span class="lms-q-figure"><img src="' + url + '" width="' + (parseInt(f.width, 10) || '') +
        '" height="' + (parseInt(f.height, 10) || '') + '" alt="Figure for this question" draggable="false">' +
        (removable ? '<button type="button" class="lms-btn lms-btn-ghost lms-q-figure-remove" data-qid="' +
          parseInt(q.id, 10) + '" data-figure="' + parseInt(f.id, 10) + '">Remove picture</button>' : '') +
        '</span>';
    }).join('');
  }
  global.lmsQuestionFigures = questionFigures;

  /** Rich HTML for LMS questions, options, and tutor replies (same pipeline as main chatbot). */
  function formatRichText(raw, opts) {
    opts = opts || {};
    var text = prepareMathText(raw, !!opts.inline);
    var html;
    var useFormatter = global.TeacherChatFormatter && typeof global.TeacherChatFormatter.formatChatResponse === 'function';
    if (useFormatter && !opts.inline && !opts.quiz) {
      html = global.TeacherChatFormatter.formatChatResponse(text);
      // Never surface internal math-stash markers in LMS tutor bubbles.
      if (/zzMATHSTASHzz\d+zzENDMATHzz/.test(html)) {
        html = (typeof global.escapeHtml === 'function' ? global.escapeHtml(text) : String(text || '')).replace(/\n/g, '<br>');
      }
    } else {
      html = (typeof global.escapeHtml === 'function' ? global.escapeHtml(text) : String(text || '')).replace(/\n/g, '<br>');
    }
    // Urdu replies read right-to-left; maths islands inside stay left-to-right (CSS).
    var rtl = lmsIsRtlText(raw) ? ' dir="rtl" lang="ur"' : '';
    if (opts.inline) {
      html = html.replace(/^<p>([\s\S]*)<\/p>$/i, '$1');
      return '<span class="lms-math-content lms-math-inline tex2jax_process"' + rtl + '>' + html + '</span>';
    }
    return '<div class="lms-math-content tex2jax_process' + (rtl ? ' lms-rtl' : '') + '"' + rtl + '>' + html + '</div>';
  };
  global.lmsFormatRichText = formatRichText;

  /** True if element text still has untypeset TeX delimiters. */
  function lmsHasRawMathDelims(el) {
    if (!el) return false;
    var t = String(el.textContent || '');
    return /\$[^$\n]+\$|\\\(|\\\[|\\begin\{/.test(t);
  }

  function lmsKatexRender(el) {
    if (!el || typeof global.renderMathInElement !== 'function') return false;
    try {
      global.renderMathInElement(el, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '$', right: '$', display: false },
          { left: '\\[', right: '\\]', display: true },
          { left: '\\(', right: '\\)', display: false }
        ],
        throwOnError: false,
        ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code']
      });
      return true;
    } catch (err) {
      return false;
    }
  }

  /**
   * Typeset math in a container. Prefer MathJax once ready; if delimiters remain
   * (or MathJax fails), fall back to KaTeX auto-render. Always typeset the root
   * only — nesting parent+children in one MathJax call can leave raw $...$.
   */
  function typesetMath(el) {
    if (!el) return Promise.resolve();
    el.classList.add('tex2jax_process');

    function afterMathJax() {
      if (lmsHasRawMathDelims(el)) lmsKatexRender(el);
      return el;
    }

    var ready = Promise.resolve();
    if (global.MathJax && global.MathJax.startup && global.MathJax.startup.promise) {
      ready = global.MathJax.startup.promise.catch(function () {});
    }

    return ready.then(function () {
      if (global.MathJax && typeof global.MathJax.typesetPromise === 'function') {
        try {
          if (typeof global.MathJax.typesetClear === 'function') {
            global.MathJax.typesetClear([el]);
          }
        } catch (e) { /* ignore */ }
        return global.MathJax.typesetPromise([el]).catch(function () {}).then(afterMathJax);
      }
      lmsKatexRender(el);
      return el;
    });
  };
  global.lmsTypesetMath = typesetMath;
  global.lmsHasRawMathDelims = lmsHasRawMathDelims;

  /* Bridge legacy _showLmsModal */
  global._showLmsModal = global.lmsOpenModal;
  global._hideLmsModal = global.lmsCloseModal;

  /* LMS action bar (teacher dashboard) — collapse/expand toggle, persisted per browser */
  global.toggleLmsActionBar = function () {
    var bar = document.getElementById('lmsActionBar');
    var btn = document.getElementById('lmsActionBarToggle');
    if (!bar || !btn) return;
    var collapsed = bar.classList.toggle('collapsed');
    btn.setAttribute('aria-expanded', String(!collapsed));
    var label = collapsed ? 'Show class actions' : 'Hide class actions';
    btn.title = label;
    btn.setAttribute('aria-label', label);
    try { localStorage.setItem('lmsActionBarCollapsed', collapsed ? '1' : '0'); } catch (e) { /* ignore */ }
  };

  document.addEventListener('DOMContentLoaded', function () {
    var bar = document.getElementById('lmsActionBar');
    if (!bar) return;
    var collapsed = false;
    try { collapsed = localStorage.getItem('lmsActionBarCollapsed') === '1'; } catch (e) { /* ignore */ }
    if (!collapsed) return;
    bar.classList.add('collapsed');
    var btn = document.getElementById('lmsActionBarToggle');
    if (btn) {
      btn.setAttribute('aria-expanded', 'false');
      btn.title = 'Show class actions';
      btn.setAttribute('aria-label', 'Show class actions');
    }
  });

  /** Topic-wise score table for diagnostic / quiz results (FEATURE-01/02). */
  global.lmsFormatTopicBreakdownHtml = function (result, opts) {
    opts = opts || {};
    var rows = (result && (result.topic_breakdown || result.all_topics)) || [];
    if (!rows.length) return '';
    var title = opts.title || 'Topic-wise results';
    var esc = typeof global.escapeHtml === 'function' ? global.escapeHtml : function (s) { return String(s || ''); };
    var html = '<div class="lms-topic-breakdown">' +
      '<h4 class="lms-topic-breakdown-title">' + esc(title) + '</h4>' +
      '<table class="lms-topic-table"><thead><tr><th>Topic</th><th>Score</th><th>%</th></tr></thead><tbody>';
    rows.forEach(function (t) {
      var name = t.topic_name || t.name || ('Topic #' + (t.topic_id || ''));
      var correct = t.correct;
      var total = t.total;
      if ((correct == null || total == null) && t.question_ids && t.question_ids.length && t.score_percent != null) {
        total = t.question_ids.length;
        correct = Math.round((Number(t.score_percent) * total) / 100);
      }
      var frac = (correct != null && total != null)
        ? (Math.round(Number(correct)) + '/' + Math.round(Number(total)))
        : '—';
      var pct = t.score_percent != null
        ? (Math.round(Number(t.score_percent) * 10) / 10) + '%'
        : '—';
      html += '<tr><td>' + esc(name) + '</td><td>' + esc(frac) + '</td><td>' + esc(pct) + '</td></tr>';
    });
    html += '</tbody></table></div>';
    return html;
  };
})(window);
