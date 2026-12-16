/* Study PDFs: upload, replace and remove the PDFs each grade's Learning Chat and
   AI Guided Practice teach from. API: /api/lms/admin/study-pdfs. */
(function () {
  'use strict';

  var picked = [];
  var sets = [];
  var bankDocs = [];
  var practice = {};

  function $(id) { return document.getElementById(id); }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  async function api(path, options) {
    var res = await fetch('/api/lms' + path, Object.assign({ credentials: 'include' }, options));
    var body = await res.json().catch(function () { return {}; });
    if (!res.ok) throw new Error((body.error && body.error.message) || 'Something went wrong. Please try again.');
    return body.data !== undefined ? body.data : body;
  }

  function message(text, ok) {
    $('spMsg').textContent = text || '';
    $('spMsg').className = 'sp-msg' + (text ? (ok ? ' is-ok' : ' is-bad') : '');
  }

  /* -- chosen files -- */

  function addFiles(files) {
    var rejected = [];
    Array.from(files || []).forEach(function (file) {
      if (!/\.pdf$/i.test(file.name)) rejected.push(file.name);
      else if (!picked.some(function (p) { return p.name.toLowerCase() === file.name.toLowerCase(); })) picked.push(file);
    });
    message(rejected.length ? 'Only PDF files can be added: ' + rejected.join(', ') : '');
    renderPicked();
  }

  function renderPicked() {
    $('spPicked').innerHTML = picked.map(function (file, i) {
      return '<li><i class="fas fa-file-pdf" aria-hidden="true"></i><span>' + esc(file.name) + '</span><small>' +
        (file.size / 1048576).toFixed(1) + ' MB</small><button type="button" data-unpick="' + i + '" aria-label="Remove ' +
        esc(file.name) + '"><i class="fas fa-times"></i></button></li>';
    }).join('');
  }

  /* -- upload -- */

  function progress(percent, text) {
    $('spProgress').classList.toggle('hidden', percent == null);
    if (percent == null) return;
    $('spProgressFill').style.width = percent + '%';
    $('spProgressPct').textContent = Math.round(percent) + '%';
    $('spProgressText').textContent = text || '';
  }

  async function waitFor(jobId) {
    var misses = 0;
    for (;;) {
      await new Promise(function (resolve) { setTimeout(resolve, 1500); });
      var state;
      try {
        state = await api('/admin/study-pdfs/progress/' + encodeURIComponent(jobId));
        misses = 0;
      } catch (err) {
        if (++misses >= 10) throw err; // a short connection drop is fine, the server goes on
        continue;
      }
      progress(state.percent || 0, state.message);
      if (state.done) return state;
    }
  }

  window.spUpload = async function (event) {
    event.preventDefault();
    var grade = $('spGrade').value;
    if (!grade) return message('Choose a grade.');
    if (!picked.length) return message('Choose at least one PDF.');
    var form = new FormData();
    form.append('grade_level', grade);
    picked.forEach(function (file) { form.append('files', file); });

    message('');
    $('spSubmit').disabled = true;
    progress(1, 'Uploading...');
    try {
      var job = await api('/admin/study-pdfs', { method: 'POST', body: form });
      var result = (await waitFor(job.job_id)).result || { added: [], errors: ['The upload did not finish.'] };
      if (result.added.length) {
        picked = [];
        renderPicked();
      }
      if (result.errors.length) message(result.errors.join(' '));
      else message(result.added.length + (result.added.length === 1 ? ' PDF' : ' PDFs') + ' added to Grade ' + grade + '.', true);
    } catch (err) {
      message(err.message);
    } finally {
      progress(null);
      $('spSubmit').disabled = false;
      $('spFiles').value = '';
      loadStudyPdfs();
    }
  };

  /* -- list -- */

  function status(tone, text, action) {
    return '<div class="sp-status"><span class="ad-pill ' + tone + '">' + text + '</span>' + (action || '') + '</div>';
  }

  function reviewLink(doc) {
    return '<a class="sp-link" href="/admin/target-bank?document=' + Number(doc.document_id) + '">Review and approve</a>';
  }

  function bankStatus(set, pdf) {
    var name = String(pdf.original_filename || '').trim().toLowerCase();
    var doc = bankDocs.find(function (d) {
      return Number(d.assessment_id) === Number(set.assessment_id) && String(d.filename || '').trim().toLowerCase() === name;
    });
    if (!doc) return '';
    var counts = doc.status_counts || {};
    var waiting = (counts.auto_verified || 0) + (counts.needs_review || 0);
    if (!waiting && !counts.approved) return ''; // the PDF has no printed questions
    if (!counts.approved) {
      return status('red', 'Question bank: none of the ' + waiting + ' questions approved yet, students cannot practise them',
        reviewLink(doc));
    }
    var text = 'Question bank: ' + (counts.approved || 0) + ' approved' + (waiting ? ', ' + waiting + ' to review' : '');
    return status(waiting ? 'amber' : 'green', text, waiting ? reviewLink(doc) : '');
  }

  function practiceStatus(pdf) {
    var s = practice[pdf.rag_thread_id];
    if (!s) return status('grey', 'AI Guided Practice: starts when a student opens it');
    if (s.status === 'ready') return status('green', 'AI Guided Practice: ' + Number(s.main_topics || 0) + (Number(s.main_topics) === 1 ? ' main topic ready' : ' main topics ready'));
    if (s.status === 'failed') {
      return status('red', 'AI Guided Practice: could not read the topics',
        '<button type="button" class="sp-link" data-retry="' + Number(s.version_id) + '">Try again</button>');
    }
    return status('amber', 'AI Guided Practice: finding topics...');
  }

  function render() {
    if (!sets.length) {
      $('spList').innerHTML = '<div class="ad-card ad-empty"><div class="ad-empty-ic"><i class="fas fa-file-pdf"></i></div>' +
        '<h3>No study PDFs yet</h3><p>Learning Chat and AI Guided Practice open for a grade once it has a PDF.</p></div>';
      return;
    }
    $('spList').innerHTML = sets.map(function (set) {
      return '<section class="ad-card"><div class="ad-card-head"><div class="ad-section-title"><div><h3>Grade ' +
        esc(set.grade_level || 'not set') + '</h3><p>' + set.pdfs.length + (set.pdfs.length === 1 ? ' PDF' : ' PDFs') + '</p></div></div></div>' +
        set.pdfs.map(function (pdf) {
          return '<article class="sp-pdf"><i class="fas fa-file-pdf" aria-hidden="true"></i><div class="sp-pdf-main"><b>' +
            esc(pdf.original_filename || 'Study PDF') + '</b>' + bankStatus(set, pdf) + practiceStatus(pdf) + '</div>' +
            '<div class="sp-actions"><button type="button" class="ad-btn ad-btn-outline ad-btn-sm" data-replace="' + Number(pdf.id) + '">Replace</button>' +
            '<button type="button" class="ad-btn ad-btn-danger-outline ad-btn-sm" data-remove="' + Number(pdf.id) + '">Remove</button></div></article>';
        }).join('') + '</section>';
    }).join('');
  }

  async function loadStudyPdfs() {
    try {
      sets = await api('/admin/study-pdfs');
    } catch (err) {
      $('spList').innerHTML = '<div class="ad-card sp-msg is-bad">' + esc(err.message) + '</div>';
      return;
    }
    render();
    var threads = sets.flatMap(function (s) { return s.pdfs.map(function (p) { return p.rag_thread_id; }); }).filter(Boolean);
    if (!threads.length) return;
    // Extra detail: the list stays usable when either of these fails.
    var extra = await Promise.all([
      api('/target-bank/documents').catch(function () { return []; }),
      api('/ai-guided-practice/admin/status?threads=' + encodeURIComponent(threads.join(','))).catch(function () { return {}; }),
    ]);
    bankDocs = extra[0] || [];
    practice = extra[1] || {};
    render();
  }
  window.loadStudyPdfs = loadStudyPdfs;

  function nameOf(id) {
    var found = sets.flatMap(function (s) { return s.pdfs; }).find(function (p) { return Number(p.id) === Number(id); });
    return (found && found.original_filename) || 'this PDF';
  }

  function replace(button) {
    var input = document.createElement('input');
    input.type = 'file';
    input.accept = 'application/pdf,.pdf';
    input.onchange = async function () {
      var file = input.files && input.files[0];
      if (!file || !confirm('Replace "' + nameOf(button.dataset.replace) + '" with "' + file.name +
        '"? Students keep the current PDF until the new one is ready.')) return;
      var form = new FormData();
      form.append('file', file);
      button.disabled = true;
      button.textContent = 'Replacing...';
      await run('/admin/study-pdfs/' + button.dataset.replace + '/replace', { method: 'POST', body: form }, 'PDF replaced.');
    };
    input.click();
  }

  async function run(path, options, done) {
    try {
      await api(path, options);
      message(done, true);
    } catch (err) {
      message(err.message);
    }
    loadStudyPdfs();
  }

  function onListClick(event) {
    var button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.replace) replace(button);
    else if (button.dataset.retry) run('/ai-guided-practice/admin/versions/' + button.dataset.retry + '/reprocess', { method: 'POST' }, '');
    else if (button.dataset.remove && confirm('Remove "' + nameOf(button.dataset.remove) + '"? Students can no longer practise from it.')) {
      button.disabled = true;
      run('/admin/study-pdfs/' + button.dataset.remove, { method: 'DELETE' }, 'PDF removed.');
    }
  }

  // Left by the question review page when it sends the admin back here.
  function showReviewNotice() {
    try {
      var notice = sessionStorage.getItem('studyPdfsNotice');
      sessionStorage.removeItem('studyPdfsNotice');
      if (notice) message(notice, true);
    } catch (err) { /* storage blocked: no notice */ }
  }

  function bind() {
    var drop = $('spDrop');
    if (!drop) return; // section not available to this admin
    $('spFiles').addEventListener('change', function () { addFiles(this.files); this.value = ''; });
    $('spPicked').addEventListener('click', function (event) {
      var button = event.target.closest('[data-unpick]');
      if (!button) return;
      picked.splice(Number(button.dataset.unpick), 1);
      renderPicked();
    });
    ['dragover', 'dragleave', 'drop'].forEach(function (type) {
      drop.addEventListener(type, function (event) {
        event.preventDefault();
        drop.classList.toggle('is-over', type === 'dragover');
        if (type === 'drop') addFiles(event.dataTransfer.files);
      });
    });
    $('spList').addEventListener('click', onListClick);
    showReviewNotice();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();
