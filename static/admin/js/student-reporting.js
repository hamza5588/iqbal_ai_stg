(function () {
  'use strict';
  const state = { options: null };
  const esc = value => String(value == null ? '' : value).replace(/[&<>'"]/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[char]));
  const jsonHeaders = { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest' };

  function pktToday() {
    const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Karachi', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(new Date());
    const get = type => parts.find(part => part.type === type).value;
    return get('year') + '-' + get('month') + '-' + get('day');
  }
  async function readJson(response) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) throw new Error(data.error || 'The request could not be completed.');
    return data;
  }
  function reportPayload() {
    return {
      cohort: document.getElementById('sr-cohort').value.trim(),
      start: document.getElementById('sr-start').value, end: document.getElementById('sr-end').value,
      test_type: 'all', assessment_id: document.getElementById('sr-assessment').value,
      student_ids: Array.from(document.getElementById('sr-students').selectedOptions).map(option => Number(option.value))
    };
  }
  function renderClassifications(assessments) {
    document.getElementById('sr-classification-tbody').innerHTML = assessments.length ? assessments.map(item => {
      const id = item.id;
      return '<tr><td>' + esc(item.title) + ' <span class="ad-help">#' + id + '</span></td><td><select id="sr-class-' + id + '"><option value="">Automatic</option><option value="Baseline"' + (item.test_type === 'Baseline' ? ' selected' : '') + '>Baseline</option><option value="FollowUp"' + (item.test_type === 'FollowUp' ? ' selected' : '') + '>FollowUp</option></select></td><td><button class="ad-btn ad-btn-outline sr-small" type="button" onclick="studentReportsClassify(' + id + ')">Save</button></td></tr>';
    }).join('') : '<tr><td colspan="3">No assessments exist.</td></tr>';
  }
  window.loadStudentReports = async function loadStudentReports() {
    const error = document.getElementById('sr-error'); error.textContent = '';
    if (!document.getElementById('sr-start').value) document.getElementById('sr-start').value = pktToday();
    if (!document.getElementById('sr-end').value) document.getElementById('sr-end').value = document.getElementById('sr-start').value;
    try {
      const query = new URLSearchParams({ cohort: document.getElementById('sr-cohort').value.trim() });
      const data = await readJson(await fetch('/admin/student-reporting/options?' + query, { cache: 'no-store', headers: { Accept: 'application/json' } }));
      state.options = data;
      const assessment = document.getElementById('sr-assessment'), chosen = assessment.value;
      const listed = data.assessments.filter(item => item.test_type || item.has_results);
      const grouped = new Map();
      listed.forEach(item => {
        if (!grouped.has(item.title)) grouped.set(item.title, []);
        grouped.get(item.title).push(item);
      });
      const reportOptions = Array.from(grouped.values()).map(items => ({
        value: items.length > 1 ? 'title:' + items[0].title : String(items[0].id),
        label: items[0].title + (items[0].test_type && items.every(item => item.test_type === items[0].test_type) ? ' — ' + items[0].test_type : '') + (items.length > 1 ? ' · ' + items.length + ' class tests' : ' · #' + items[0].id)
      }));
      assessment.innerHTML = '<option value="all">All tests created on selected date</option>' + reportOptions.map(item => '<option value="' + esc(item.value) + '">' + esc(item.label) + '</option>').join('');
      if (reportOptions.some(item => item.value === chosen)) assessment.value = chosen;
      document.getElementById('sr-students').innerHTML = data.students.map(item => '<option value="' + item.id + '">' + esc(item.name + (item.class_standard ? ' · Class ' + item.class_standard : '')) + '</option>').join('');
      renderClassifications(data.assessments);
    } catch (err) { error.textContent = err.message; }
  };
  document.getElementById('sr-start').addEventListener('change', event => {
    document.getElementById('sr-end').value = event.target.value;
  });
  window.studentReportsClassify = async function studentReportsClassify(assessmentId) {
    const testType = document.getElementById('sr-class-' + assessmentId).value;
    try {
      await readJson(await fetch('/admin/student-reporting/assessments/' + assessmentId + '/classification', { method: 'PUT', headers: jsonHeaders, body: JSON.stringify({ cohort: 'default', test_type: testType, followup_order: null }) }));
      document.getElementById('sr-error').textContent = 'Assessment classification saved.';
      await window.loadStudentReports();
    } catch (err) { document.getElementById('sr-error').textContent = err.message; }
  };
  const fmtDate = value => {
    const date = new Date(value + 'T00:00:00');
    return isNaN(date) ? String(value) : date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  };
  const fmtSeconds = seconds => {
    const total = Math.round(Number(seconds) || 0);
    if (!total) return '—';
    const m = Math.floor(total / 60), s = total % 60;
    return m >= 60 ? Math.floor(m / 60) + 'h ' + (m % 60) + 'm' : (m ? m + 'm ' + (s ? s + 's' : '') : s + 's').trim();
  };
  function scoreTone(score) {
    if (score == null) return '';
    return score >= 0.7 ? 'good' : score >= 0.5 ? 'mid' : 'low';
  }
  function statTile(icon, label, value, tone) {
    return '<div class="sr-kpi' + (tone ? ' sr-tone-' + tone : '') + '"><span class="sr-kpi-ic"><i class="fas ' + icon + '"></i></span>' +
      '<div><span>' + esc(label) + '</span><strong>' + value + '</strong></div></div>';
  }
  function renderFiles(files) {
    if (!files.length) {
      return '<div class="sr-empty-state sr-compact"><i class="fas fa-inbox"></i><strong>No submitted attempts match these filters</strong>' +
        '<span>No workbook will be generated. Try another date or assessment.</span></div>';
    }
    return '<h4 class="sr-h4">Excel files <span class="sr-count">' + files.length + '</span></h4>' +
      '<p class="ad-help sr-tight">One file per quiz title and day; all classes of the same quiz merge into one file.</p>' +
      '<ul class="sr-files">' + files.map(item => {
        const name = item.filename || (item.test_type + '_' + item.test_date + '.xlsx');
        const merged = item.assessment_ids && item.assessment_ids.length > 1 ? '<span class="sr-chip">' + item.assessment_ids.length + ' classes merged</span>' : '';
        return '<li><span class="sr-file-ic"><i class="fas fa-file-excel"></i></span><div class="sr-file-main"><strong>' + esc(name) + '</strong>' +
          '<span>' + (item.title ? esc(item.title) + ' · ' : '') + esc(item.test_type || '') + ' · ' + esc(fmtDate(item.test_date)) + '</span></div>' +
          '<div class="sr-file-meta"><span class="sr-chip">' + item.rows + ' students</span>' +
          (item.question_rows ? '<span class="sr-chip">' + item.question_rows + ' question rows</span>' : '') + merged + '</div></li>';
      }).join('') + '</ul>';
  }
  function renderTiming(timing) {
    const students = (timing && timing.students) || [];
    if (!students.length) return '';
    const rows = students.map(s => {
      const quizzes = s.quizzes || [];
      const quizText = quizzes.length ? quizzes.map(q => esc((q.test_type || 'Quiz') + (q.test_date ? ' ' + fmtDate(q.test_date) : '')) + ': ' +
        (q.wall_clock_minutes != null ? esc(q.wall_clock_minutes) + ' min' : 'n/a')).join('<br>') : '—';
      const dwell = quizzes.reduce((sum, q) => sum + (Number(q.question_dwell_total_seconds) || 0), 0);
      return '<tr><td><strong>' + esc(s.name || s.email || ('Student ' + s.student_id)) + '</strong>' + (s.name && s.email ? '<div class="ad-help sr-tight">' + esc(s.email) + '</div>' : '') + '</td>' +
        '<td>' + fmtSeconds(s.learning_chat_seconds) + '</td><td>' + fmtSeconds(s.ai_guided_practice_seconds) + '</td>' +
        '<td class="sr-nowrap">' + quizText + '</td><td>' + fmtSeconds(dwell) + '</td></tr>';
    }).join('');
    return '<details class="sr-timing"' + (students.length <= 8 ? ' open' : '') + '><summary><h4 class="sr-h4">Time spent per student <span class="sr-count">' + students.length + '</span></h4></summary>' +
      '<div class="ad-table-scroll"><table class="ad-table sr-table"><thead><tr><th>Student</th><th>Learning Chat</th><th>AI-Guided Practice</th><th>Quiz time</th><th>Question time</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></div></details>';
  }
  window.studentReportsPreview = async function studentReportsPreview() {
    const target = document.getElementById('sr-preview'), error = document.getElementById('sr-error');
    error.textContent = '';
    target.innerHTML = '<div class="sr-loading" role="status"><span></span><span></span><span></span><p>Building preview…</p></div>';
    try {
      const data = await readJson(await fetch('/admin/student-reporting/preview', { method: 'POST', headers: jsonHeaders, body: JSON.stringify(reportPayload()) }));
      const filters = data.filters;
      const score = data.average_score == null ? '—' : (data.average_score * 100).toFixed(1) + '%';
      const range = fmtDate(filters.start) + (filters.end !== filters.start ? ' – ' + fmtDate(filters.end) : '');
      target.innerHTML =
        '<div class="sr-summary-bar"><span class="sr-chip"><i class="far fa-calendar"></i>' + esc(range) + '</span></div>' +
        '<div class="sr-kpis">' +
          statTile('fa-user-graduate', 'Students', data.matching_students) +
          statTile('fa-clipboard-check', 'Submitted attempts', data.attempts) +
          statTile('fa-bullseye', 'Average score', score, scoreTone(data.average_score)) +
          statTile('fa-file-excel', 'Excel files', data.files.length) +
        '</div>' +
        (data.warnings.length
          ? '<div class="sr-callout sr-callout-warn"><i class="fas fa-exclamation-triangle"></i><div><strong>Some data is missing</strong><ul>' + data.warnings.map(item => '<li>' + esc(item) + '</li>').join('') + '</ul></div></div>'
          : '<div class="sr-callout sr-callout-ok"><i class="fas fa-check-circle"></i><div><strong>All requested data is available.</strong> The Excel is ready to generate.</div></div>') +
        renderFiles(data.files) +
        renderTiming(data.time_tracking) +
        '<p class="ad-help sr-rule"><i class="fas fa-info-circle"></i> ' + esc(data.attempt_rule) + '</p>';
    } catch (err) {
      error.textContent = err.message;
      target.innerHTML = '<div class="sr-empty-state sr-compact"><i class="fas fa-exclamation-circle"></i><strong>Preview could not be generated</strong><span>' + esc(err.message) + '</span></div>';
    }
  };
  window.studentReportsDownload = async function studentReportsDownload() {
    const button = document.getElementById('sr-download'), error = document.getElementById('sr-error');
    button.disabled = true; error.textContent = '';
    try {
      const response = await fetch('/admin/student-reporting/export', { method: 'POST', headers: jsonHeaders, body: JSON.stringify(reportPayload()) });
      if (!response.ok) { const data = await response.json().catch(() => ({})); throw new Error(data.error || 'Report could not be generated.'); }
      const disposition = response.headers.get('Content-Disposition') || '';
      const match = disposition.match(/filename\*?=(?:UTF-8''|\")?([^";]+)/i);
      const filename = match ? decodeURIComponent(match[1].replace(/"/g, '')) : 'Student_Performance_Report.xlsx';
      const url = URL.createObjectURL(await response.blob()), link = document.createElement('a');
      link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (err) { error.textContent = err.message; }
    finally { button.disabled = false; }
  };
})();
