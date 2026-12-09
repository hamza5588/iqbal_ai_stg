/**
 * IqbalAI — Teacher Quiz Analytics (reference implementation)
 * ------------------------------------------------------------------
 * Pure functions, no dependencies. Works in the browser (window.TeacherAnalytics)
 * and in Node (module.exports). The backend can run this file as-is, or port the
 * same formulas to SQL / Python — every formula is written out in the comments and
 * in docs/METRICS.md, and tests/ check the numbers.
 *
 * Input: a dataset object (see docs/DATA_CONTRACT.md and sample/sample_dataset.json):
 *   { teachers[], classes[], students[], quizzes[], quiz_assignments[],
 *     questions[], attempts[], responses[], learning_usage[] }
 *
 * Main entry points:
 *   teacherHome(data, teacherId)                    → the teacher's classes + quiz list cards
 *   quizAnalytics(data, quizId, {classIds})         → the quiz detail page (client feedback items 1–4)
 *   classTrends(data, {classIds})                   → trends across quizzes (progress, topics, learning time)
 *   studentReport(data, studentId)                  → one student across all quizzes (+ goals, badges, report card EN/UR)
 *   quizAnalytics(...).action_plan / classTrends(...).action_plan → what the teacher does next (rule-based)
 *   aiSuggestionPrompt(quizResult, {language})      → prompt for the optional AI-suggestions button
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TeacherAnalytics = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  /* ======================= configuration (all thresholds in one place) ======================= */
  const DEFAULT_CONFIG = {
    passMark: 0.5,            // a student "passes" a quiz at ≥ 50 % correct
    strongTopic: 0.7,         // topic is a STRONG area when class % correct ≥ 70 %
    weakTopic: 0.5,           // topic is a WEAK area when class % correct < 50 % (between = DEVELOPING)
    studentMastered: 0.7,     // a student has mastered a topic at ≥ 70 % correct on it
    studentStruggling: 0.5,   // a student struggles on a topic below 50 % correct
    easyQuestion: 0.8,        // question is EASY when ≥ 80 % of students got it right
    hardQuestion: 0.5,        // question is HARD when < 50 % got it right (between = MEDIUM)
    misconceptionShare: 0.3,  // one wrong option chosen by ≥ 30 % of students → likely misconception
    misconceptionMinStudents: 3,
    lowSampleResponses: 5,    // fewer responses than this → "low sample" warning on the figure
    fastSecondsPerQuestion: 30, // finished faster than 30 s per question → flag as possibly guessed
    attemptPolicy: 'first',   // if a student took the same quiz twice: 'first' | 'latest' | 'best'
    scoreBands: [             // overall score distribution
      { key: 'urgent',  label: 'Below 40%', min: 0,   max: 0.4 },
      { key: 'support', label: '40–49%',    min: 0.4, max: 0.5 },
      { key: 'ontrack', label: '50–69%',    min: 0.5, max: 0.7 },
      { key: 'strong',  label: '70–100%',   min: 0.7, max: 1.0001 }
    ],
    noTopicLabel: '(no topic recorded)',
    // action plan, goals and badges (docs/METRICS.md → "Action plan")
    planMaxTopics: 3,         // re-teach at most 3 topics per quiz (the weakest by number of struggling students)
    wholeClassShare: 0.6,     // re-teach to the whole class when ≥ 60 % of students struggle on the topic, otherwise a small group
    practiceTargetMin: 30,    // weekly Learning Chat + AI-Guided Practice goal (minutes)
    peerMaxPerHelper: 2,      // a peer helper is paired with at most 2 learners
    blankShareAlert: 0.05,    // suggest "reduce blank answers" when ≥ 5 % of answers are blank
    targetAverageGain: 10,    // next-quiz class average target = current + 10 points (rounded to 5)
    targetStudentGain: 10,    // a student's next-quiz target = latest + 10 points (at least the pass mark)
    improverPoints: 10,       // Big Improver badge / "improved" verdict: +10 points or more
    starScore: 0.8,           // Star Score badge at 80 %+
    toolNames: { learningPath: 'Learning Path', practice: 'AI-Guided Practice', chat: 'Learning Chat' }  // IqbalAI feature names used in the advice
  };

  /* ======================= small helpers ======================= */
  const sum = a => a.reduce((x, y) => x + y, 0);
  const mean = a => (a.length ? sum(a) / a.length : null);
  const median = a => { if (!a.length) return null; const s = [...a].sort((x, y) => x - y), m = Math.floor(s.length / 2); return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
  const stdev = a => { if (a.length < 2) return null; const m = mean(a); return Math.sqrt(sum(a.map(x => (x - m) ** 2)) / (a.length - 1)); };
  const ratio = (n, d) => (d ? n / d : null);
  const round = (x, dp = 4) => (x === null || x === undefined || Number.isNaN(x) ? null : Math.round(x * 10 ** dp) / 10 ** dp);
  const pct = x => (x === null || x === undefined ? null : round(x * 100, 1));          // 0.5634 → 56.3
  const blank = v => v === null || v === undefined || String(v).trim() === '';
  const opt = v => (blank(v) ? null : String(v).trim().toUpperCase());
  const groupBy = (a, f) => { const m = new Map(); for (const x of a) { const k = f(x); if (!m.has(k)) m.set(k, []); m.get(k).push(x); } return m; };
  const pearson = (xs, ys) => { const n = xs.length; if (n < 3) return null; const mx = mean(xs), my = mean(ys); let sxy = 0, sxx = 0, syy = 0; for (let i = 0; i < n; i++) { sxy += (xs[i] - mx) * (ys[i] - my); sxx += (xs[i] - mx) ** 2; syy += (ys[i] - my) ** 2; } return sxx && syy ? sxy / Math.sqrt(sxx * syy) : null; };
  const slope = (xs, ys) => { const n = xs.length; if (n < 2) return null; const mx = mean(xs), my = mean(ys); let sxy = 0, sxx = 0; for (let i = 0; i < n; i++) { sxy += (xs[i] - mx) * (ys[i] - my); sxx += (xs[i] - mx) ** 2; } return sxx ? sxy / sxx : null; };
  const topicKey = (d, t) => `${d || ''}\u0001${t || ''}`;
  const status3 = (p, cfg) => (p === null ? null : p >= cfg.strongTopic ? 'strong' : p < cfg.weakTopic ? 'weak' : 'developing');
  const difficulty = (p, cfg) => (p === null ? null : p >= cfg.easyQuestion ? 'easy' : p < cfg.hardQuestion ? 'hard' : 'medium');

  /* ======================= indexing (build once per dataset) ======================= */
  const IDX = new WeakMap();
  function index(data) {
    if (IDX.has(data)) return IDX.get(data);
    const ix = {
      teacher: new Map((data.teachers || []).map(t => [t.teacher_id, t])),
      cls: new Map((data.classes || []).map(c => [c.class_id, c])),
      student: new Map((data.students || []).map(s => [s.student_id, s])),
      quiz: new Map((data.quizzes || []).map(q => [q.quiz_id, q])),
      question: new Map((data.questions || []).map(q => [q.question_id, q])),
      respByAttempt: groupBy(data.responses || [], r => r.attempt_id),
      attemptsByQuiz: groupBy(data.attempts || [], a => a.quiz_id),
      usageByStudent: groupBy(data.learning_usage || [], u => u.student_id)
    };
    IDX.set(data, ix);
    return ix;
  }

  /**
   * Score one attempt.
   * Source of truth = the individual responses (selected option vs the correct option of the
   * exact question version the student saw). Unanswered questions count as not correct.
   * score = correct / total_questions_of_quiz.
   * If the attempt has fewer response rows than the quiz has questions (incomplete import),
   * we fall back to the reported marks (reported_correct / reported_total) for the overall
   * score and EXCLUDE the attempt from topic and question statistics (flag: incomplete).
   */
  function scoreAttempt(ix, attempt, quiz) {
    const rows = ix.respByAttempt.get(attempt.attempt_id) || [];
    const items = rows.map(r => {
      const q = ix.question.get(r.question_id) || {};
      const sel = opt(r.selected_option), cor = opt(q.correct_option);
      const correct = r.is_correct !== undefined && r.is_correct !== null ? !!r.is_correct : (sel !== null && cor !== null && sel === cor);
      return { r, q, sel, cor, correct, answered: sel !== null };
    });
    const total = quiz.total_questions || items.length;
    const hasRep = attempt.reported_total !== null && attempt.reported_total !== undefined;
    const complete = items.length >= total;
    const correct = items.filter(i => i.correct).length;
    let score = ratio(correct, total), source = 'responses';
    if (!complete) {
      if (hasRep && attempt.reported_total > 0 && attempt.reported_correct !== null && attempt.reported_correct !== undefined) { score = attempt.reported_correct / attempt.reported_total; source = 'reported'; }
      else source = 'responses_incomplete';
    }
    const reportedMismatch = hasRep ? (attempt.reported_total !== total || attempt.reported_correct !== correct) : false;
    return {
      attempt, student: ix.student.get(attempt.student_id) || { student_id: attempt.student_id, student_name: attempt.student_id },
      items, total, correct: source === 'reported' ? attempt.reported_correct : correct,
      incorrect: items.filter(i => i.answered && !i.correct).length, unanswered: items.filter(i => !i.answered).length + Math.max(0, total - items.length),
      score, complete, source, reportedMismatch,
      fast: false
    };
  }

  /** Attempts of one quiz for the chosen classes, one per student (attempt policy). */
  function quizAttempts(data, quizId, classIds, cfg) {
    const ix = index(data); const quiz = ix.quiz.get(quizId);
    if (!quiz) throw new Error(`Unknown quiz ${quizId}`);
    const allow = classIds && classIds.length ? new Set(classIds) : null;
    const scored = (ix.attemptsByQuiz.get(quizId) || [])
      .filter(a => { const s = ix.student.get(a.student_id); return s && (!allow || allow.has(s.class_id)); })
      .map(a => scoreAttempt(ix, a, quiz));
    const byStu = groupBy(scored, s => s.attempt.student_id); const out = [];
    for (const list of byStu.values()) {
      list.sort((x, y) => String(x.attempt.submitted_at).localeCompare(String(y.attempt.submitted_at)));
      out.push(cfg.attemptPolicy === 'latest' ? list[list.length - 1] : cfg.attemptPolicy === 'best' ? list.reduce((b, x) => ((x.score ?? -1) > (b.score ?? -1) ? x : b)) : list[0]);
    }
    out.forEach(s => { s.fast = s.attempt.time_taken_min !== null && s.attempt.time_taken_min !== undefined && s.total ? (s.attempt.time_taken_min * 60) / s.total < cfg.fastSecondsPerQuestion : false; });
    return { quiz, ix, scored: out };
  }

  /** Students expected to take the quiz = students of the classes the quiz was assigned to. */
  function expectedStudents(data, quizId, classIds) {
    const ix = index(data); const allow = classIds && classIds.length ? new Set(classIds) : null;
    const assigned = new Set((data.quiz_assignments || []).filter(x => x.quiz_id === quizId).map(x => x.class_id));
    return (data.students || []).filter(s => assigned.has(s.class_id) && (!allow || allow.has(s.class_id)) && (s.active !== false));
  }

  /* =========================================================================================
   * 1) QUIZ DETAIL — everything the teacher sees after clicking one quiz
   * ========================================================================================= */
  function quizAnalytics(data, quizId, opts = {}) {
    const cfg = { ...DEFAULT_CONFIG, ...(opts.config || {}) };
    const { quiz, ix, scored } = quizAttempts(data, quizId, opts.classIds, cfg);
    const expected = expectedStudents(data, quizId, opts.classIds);
    const tookIds = new Set(scored.map(s => s.attempt.student_id));
    const missing = expected.filter(s => !tookIds.has(s.student_id)).sort((a, b) => String(a.student_name).localeCompare(String(b.student_name)));
    const withScore = scored.filter(s => s.score !== null);
    const stats = withScore.filter(s => s.complete);   // used for topic / question statistics
    const scores = withScore.map(s => s.score);
    const warnings = [];
    const inc = scored.filter(s => !s.complete);
    if (inc.length) warnings.push({ code: 'incomplete_responses', count: inc.length, message: `${inc.length} attempt(s) have fewer answers recorded than the quiz has questions; their reported marks are used for the score, but they are left out of topic and question statistics.`, students: inc.map(s => s.student.student_name) });
    const mm = scored.filter(s => s.complete && s.reportedMismatch);
    if (mm.length) warnings.push({ code: 'reported_marks_mismatch', count: mm.length, message: `${mm.length} attempt(s) have stored marks that differ from their answers; marks were recalculated from the answers.`, students: mm.map(s => s.student.student_name) });
    if (missing.length) warnings.push({ code: 'not_attempted', count: missing.length, message: `${missing.length} student(s) of the class did not take this quiz.`, students: missing.map(s => s.student_name) });

    /* ---- 1. Overall quiz performance ---- */
    const times = scored.map(s => s.attempt.time_taken_min).filter(t => t !== null && t !== undefined);
    const bands = cfg.scoreBands.map(b => { const n = scores.filter(x => x >= b.min && x < b.max).length; return { key: b.key, label: b.label, students: n, pct: pct(ratio(n, scores.length)) }; });
    const overview = {
      students_expected: expected.length, students_attempted: scored.length, participation_pct: pct(ratio(scored.length, expected.length)),
      questions: quiz.total_questions, responses: sum(stats.map(s => s.items.length)),
      average_score_pct: pct(mean(scores)), median_score_pct: pct(median(scores)), highest_score_pct: pct(scores.length ? Math.max(...scores) : null), lowest_score_pct: pct(scores.length ? Math.min(...scores) : null),
      std_dev_pct: pct(stdev(scores)),
      average_correct: round(mean(withScore.map(s => s.correct)), 2), out_of: quiz.total_questions,
      passed: scores.filter(x => x >= cfg.passMark).length, pass_rate_pct: pct(ratio(scores.filter(x => x >= cfg.passMark).length, scores.length)),
      score_bands: bands,
      average_time_min: round(mean(times), 2), median_time_min: round(median(times), 2),
      fast_finishers: scored.filter(s => s.fast).map(s => ({ student_id: s.student.student_id, student_name: s.student.student_name, time_taken_min: s.attempt.time_taken_min, score_pct: pct(s.score) })),
      unanswered_responses: sum(stats.map(s => s.unanswered))
    };

    /* ---- 2. Subtopic-wise breakdown (Domain → Topic) ---- */
    const allItems = stats.flatMap(s => s.items.map(i => ({ ...i, s })));
    const byTopic = groupBy(allItems, i => topicKey(i.q.domain, i.q.topic));
    const subtopics = [...byTopic.entries()].map(([k, items]) => {
      const [domain, topic] = k.split('\u0001');
      const correct = items.filter(i => i.correct).length, answered = items.filter(i => i.answered).length;
      const incorrect = answered - correct, unanswered = items.length - answered;
      const perStu = [...groupBy(items, i => i.s.student.student_id).values()].map(l => ({ s: l[0].s, p: ratio(l.filter(i => i.correct).length, l.length), c: l.filter(i => i.correct).length, n: l.length }));
      const p = ratio(correct, items.length);
      return {
        domain: domain || null, topic: topic || cfg.noTopicLabel,
        question_nos: [...new Set(items.map(i => i.q.question_no))].sort((a, b) => a - b),
        responses: items.length, correct, incorrect, unanswered,
        pct_correct: pct(p), pct_incorrect: pct(ratio(incorrect, items.length)), pct_unanswered: pct(ratio(unanswered, items.length)),
        students: perStu.length,
        students_mastered: perStu.filter(x => x.p >= cfg.studentMastered).length,
        students_struggling: perStu.filter(x => x.p < cfg.studentStruggling).length,
        struggling_students: perStu.filter(x => x.p < cfg.studentStruggling).sort((a, b) => a.p - b.p).map(x => ({ student_id: x.s.student.student_id, student_name: x.s.student.student_name, class_id: x.s.student.class_id, correct: x.c, out_of: x.n })),
        status: status3(p, cfg), low_sample: items.length < cfg.lowSampleResponses
      };
    }).sort((a, b) => (a.domain || '').localeCompare(b.domain || '') || (a.pct_correct ?? 0) - (b.pct_correct ?? 0));
    const domains = [...groupBy(allItems, i => i.q.domain || '').entries()].map(([d, items]) => {
      const c = items.filter(i => i.correct).length, ans = items.filter(i => i.answered).length;
      return { domain: d || null, responses: items.length, correct: c, incorrect: ans - c, unanswered: items.length - ans, pct_correct: pct(ratio(c, items.length)), pct_incorrect: pct(ratio(ans - c, items.length)), status: status3(ratio(c, items.length), cfg), topics: subtopics.filter(t => (t.domain || '') === d).length };
    }).sort((a, b) => (a.domain || '').localeCompare(b.domain || ''));

    /* ---- 3. Question-wise performance ---- */
    // students sorted by total score → top / bottom 27 % groups for the discrimination index
    const ranked = [...stats].sort((a, b) => b.score - a.score); const g = Math.max(1, Math.round(ranked.length * 0.27));
    const top = new Set(ranked.slice(0, g).map(s => s.attempt.attempt_id)), bottom = new Set(ranked.slice(-g).map(s => s.attempt.attempt_id));
    const byQno = groupBy(allItems, i => i.q.question_no);
    const questions = [...byQno.entries()].sort((a, b) => a[0] - b[0]).map(([qno, items]) => {
      const correct = items.filter(i => i.correct).length, answered = items.filter(i => i.answered).length;
      const p = ratio(correct, items.length);
      const versions = [...groupBy(items, i => i.q.question_id).values()].map(vi => {
        const q = vi[0].q; const opts = {}; vi.forEach(i => { const k = i.sel || 'Blank'; opts[k] = (opts[k] || 0) + 1; });
        const wrong = Object.entries(opts).filter(([k]) => k !== 'Blank' && k !== opt(q.correct_option)).sort((a, b) => b[1] - a[1]);
        const tw = wrong[0] ? { option: wrong[0][0], students: wrong[0][1], pct: pct(ratio(wrong[0][1], vi.length)) } : null;
        return {
          question_id: q.question_id, version: q.version || 1, text: q.text, correct_option: q.correct_option,
          classes: [...new Set(vi.map(i => (ix.cls.get(i.s.student.class_id) || {}).class_name || i.s.student.class_id))].sort(),
          responses: vi.length, correct: vi.filter(i => i.correct).length, pct_correct: pct(ratio(vi.filter(i => i.correct).length, vi.length)),
          option_counts: opts, top_wrong_option: tw,
          misconception: !!(tw && tw.students >= cfg.misconceptionMinStudents && tw.students / vi.length >= cfg.misconceptionShare)
        };
      });
      const pu = ratio(items.filter(i => top.has(i.s.attempt.attempt_id) && i.correct).length, items.filter(i => top.has(i.s.attempt.attempt_id)).length);
      const pl = ratio(items.filter(i => bottom.has(i.s.attempt.attempt_id) && i.correct).length, items.filter(i => bottom.has(i.s.attempt.attempt_id)).length);
      const disc = pu === null || pl === null ? null : pu - pl;
      const q0 = items[0].q; const mv = versions.filter(v => v.misconception);
      return {
        question_no: qno, domain: q0.domain || null, topic: q0.topic || cfg.noTopicLabel, text: versions.length === 1 ? versions[0].text : q0.text,
        responses: items.length, correct, incorrect: answered - correct, unanswered: items.length - answered,
        pct_correct: pct(p), pct_incorrect: pct(ratio(answered - correct, items.length)), difficulty: difficulty(p, cfg),
        discrimination: round(disc, 2), review_flag: disc !== null && disc < 0.1 && stats.length >= 10 ? 'Strong and weak students did about equally well — check the question/answer key' : null,
        misconception: mv.length > 0, misconception_note: mv.length ? mv.map(v => `${v.top_wrong_option.pct}% chose ${v.top_wrong_option.option} (correct: ${v.correct_option})${versions.length > 1 ? ` — ${v.classes.join(', ')}` : ''}`).join('; ') : null,
        versions, has_class_versions: versions.length > 1, low_sample: items.length < cfg.lowSampleResponses
      };
    });

    /* ---- 4. Whole-class picture: strong and weak areas, what to re-teach ---- */
    const rel = subtopics.filter(t => !t.low_sample);
    const strong = rel.filter(t => t.status === 'strong').sort((a, b) => b.pct_correct - a.pct_correct);
    const weak = rel.filter(t => t.status === 'weak').sort((a, b) => a.pct_correct - b.pct_correct);
    const students = withScore.map(s => {
      const per = [...groupBy(s.complete ? s.items : [], i => topicKey(i.q.domain, i.q.topic)).entries()].map(([k, l]) => ({ k, p: ratio(l.filter(i => i.correct).length, l.length) }));
      return {
        student_id: s.student.student_id, student_name: s.student.student_name, class_id: s.student.class_id, class_name: (ix.cls.get(s.student.class_id) || {}).class_name || null,
        correct: s.correct, out_of: s.total, score_pct: pct(s.score), passed: s.score >= cfg.passMark, time_taken_min: s.attempt.time_taken_min ?? null, fast_finisher: s.fast,
        weak_topics: per.filter(x => x.p < cfg.studentStruggling).map(x => x.k.split('\u0001')[1] || cfg.noTopicLabel),
        score_source: s.source
      };
    }).sort((a, b) => a.score_pct - b.score_pct);
    const needSupport = students.filter(s => !s.passed);
    const hardest = [...questions].sort((a, b) => a.pct_correct - b.pct_correct)[0];
    const summary = [];
    summary.push(`${overview.students_attempted} of ${overview.students_expected || overview.students_attempted} students took this quiz. Class average: ${overview.average_score_pct}% (${overview.average_correct} of ${quiz.total_questions} correct).`);
    summary.push(`${overview.passed} students (${overview.pass_rate_pct}%) scored ${Math.round(cfg.passMark * 100)}% or more; ${needSupport.length} need support.`);
    if (strong.length) summary.push(`Strong areas: ${strong.slice(0, 3).map(t => `${t.topic} (${t.pct_correct}%)`).join(', ')}.`);
    if (weak.length) summary.push(`Weak areas to re-teach: ${weak.slice(0, 3).map(t => `${t.topic} (${t.pct_correct}%, ${t.students_struggling} students struggling)`).join(', ')}.`);
    if (hardest) summary.push(`Hardest question: Q${hardest.question_no} (${hardest.topic}) — only ${hardest.pct_correct}% correct${hardest.misconception ? `; ${hardest.misconception_note}` : ''}.`);
    if (overview.fast_finishers.length) summary.push(`${overview.fast_finishers.length} students finished very fast (under ${cfg.fastSecondsPerQuestion} s per question) and may have guessed.`);

    const byClass = [...groupBy(withScore, s => s.student.class_id).entries()].map(([cid, l]) => {
      const sc = l.map(s => s.score); const its = l.filter(s => s.complete).flatMap(s => s.items);
      const tps = [...groupBy(its, i => topicKey(i.q.domain, i.q.topic)).entries()].map(([k, x]) => ({ topic: k.split('\u0001')[1] || cfg.noTopicLabel, p: ratio(x.filter(i => i.correct).length, x.length), n: x.length })).filter(t => t.n >= cfg.lowSampleResponses).sort((a, b) => a.p - b.p);
      return { class_id: cid, class_name: (ix.cls.get(cid) || {}).class_name || cid, students: l.length, average_score_pct: pct(mean(sc)), pass_rate_pct: pct(ratio(sc.filter(x => x >= cfg.passMark).length, sc.length)), weakest_topic: tps[0] ? { topic: tps[0].topic, pct_correct: pct(tps[0].p) } : null, strongest_topic: tps.length ? { topic: tps[tps.length - 1].topic, pct_correct: pct(tps[tps.length - 1].p) } : null };
    }).sort((a, b) => a.class_name.localeCompare(b.class_name));

    const stuTopic = new Map(stats.map(s => [s.student.student_id, [...groupBy(s.items, i => topicKey(i.q.domain, i.q.topic)).entries()].map(([k, l]) => ({ topic: k.split('\u0001')[1] || cfg.noTopicLabel, c: l.filter(i => i.correct).length, n: l.length, p: ratio(l.filter(i => i.correct).length, l.length) }))]));
    const usage = (data.learning_usage || []).filter(u => u.period_end_quiz_id === quiz.quiz_id);
    const action_plan = buildQuizPlan({ quiz, cfg, overview, subtopics, questions, students, notAttempted: missing, stuTopic, usage });
    return {
      meta: { quiz_id: quiz.quiz_id, title: quiz.title, quiz_date: quiz.quiz_date, is_diagnostic: !!quiz.is_diagnostic, class_ids: opts.classIds || null, generated_at: new Date().toISOString(), config: cfg, warnings },
      overview, domains, subtopics, questions,
      class_picture: {
        summary, strong_areas: strong.slice(0, 5), weak_areas: weak.slice(0, 5),
        misconceptions: questions.filter(q => q.misconception).map(q => ({ question_no: q.question_no, topic: q.topic, note: q.misconception_note })),
        remedial_groups: weak.map(t => ({ domain: t.domain, topic: t.topic, pct_correct: t.pct_correct, students: t.struggling_students })),
        students_needing_support: needSupport
      },
      action_plan,
      students, by_class: byClass, not_attempted: missing.map(s => ({ student_id: s.student_id, student_name: s.student_name, class_id: s.class_id }))
    };
  }

  /* =========================================================================================
   * 2) CLASS TRENDS — across all quizzes of the class (progress, topics, learning time)
   * ========================================================================================= */
  function classTrends(data, opts = {}) {
    const cfg = { ...DEFAULT_CONFIG, ...(opts.config || {}) }; const ix = index(data);
    const allow = opts.classIds && opts.classIds.length ? new Set(opts.classIds) : null;
    const quizIds = new Set((data.quiz_assignments || []).filter(a => !allow || allow.has(a.class_id)).map(a => a.quiz_id));
    const quizzes = (data.quizzes || []).filter(q => quizIds.has(q.quiz_id)).sort((a, b) => String(a.quiz_date).localeCompare(String(b.quiz_date)));
    const perQuiz = quizzes.map(q => ({ q, ...quizAttempts(data, q.quiz_id, opts.classIds, cfg) }));

    // a) class progress per quiz (one line per class + all selected classes)
    const classIds = allow ? [...allow] : [...new Set((data.students || []).map(s => s.class_id))];
    const timeline = perQuiz.map(({ q, scored }) => {
      const sc = scored.filter(s => s.score !== null); const exp = expectedStudents(data, q.quiz_id, opts.classIds);
      return {
        quiz_id: q.quiz_id, title: q.title, quiz_date: q.quiz_date, is_diagnostic: !!q.is_diagnostic,
        students_attempted: sc.length, students_expected: exp.length, participation_pct: pct(ratio(sc.length, exp.length)),
        average_score_pct: pct(mean(sc.map(s => s.score))), median_score_pct: pct(median(sc.map(s => s.score))), pass_rate_pct: pct(ratio(sc.filter(s => s.score >= cfg.passMark).length, sc.length)),
        by_class: classIds.map(cid => { const l = sc.filter(s => s.student.class_id === cid); return { class_id: cid, class_name: (ix.cls.get(cid) || {}).class_name || cid, students: l.length, average_score_pct: pct(mean(l.map(s => s.score))) }; })
      };
    });
    timeline.forEach((t, i) => { t.change_vs_previous_pct = i && t.average_score_pct !== null && timeline[i - 1].average_score_pct !== null ? round(t.average_score_pct - timeline[i - 1].average_score_pct, 1) : null; });

    // b) topic strength over time (matrix topic × quiz, % correct)
    const topicRows = new Map();
    perQuiz.forEach(({ q, scored }) => {
      const its = scored.filter(s => s.complete).flatMap(s => s.items);
      for (const [k, l] of groupBy(its, i => topicKey(i.q.domain, i.q.topic))) {
        if (!topicRows.has(k)) topicRows.set(k, { domain: k.split('\u0001')[0] || null, topic: k.split('\u0001')[1] || cfg.noTopicLabel, by_quiz: {} });
        topicRows.get(k).by_quiz[q.quiz_id] = { pct_correct: pct(ratio(l.filter(i => i.correct).length, l.length)), responses: l.length };
      }
    });
    const topics = [...topicRows.values()].map(t => {
      const pts = quizzes.map(q => t.by_quiz[q.quiz_id]).filter(Boolean);
      const latest = pts[pts.length - 1];
      return { ...t, times_tested: pts.length, latest_pct_correct: latest ? latest.pct_correct : null, first_pct_correct: pts[0] ? pts[0].pct_correct : null, change_pct: pts.length > 1 ? round(latest.pct_correct - pts[0].pct_correct, 1) : null, status: latest ? status3(latest.pct_correct / 100, cfg) : null };
    }).sort((a, b) => (a.domain || '').localeCompare(b.domain || '') || (a.latest_pct_correct ?? 0) - (b.latest_pct_correct ?? 0));

    // c) every student's marks across quizzes + change since their first quiz
    const stuIds = (data.students || []).filter(s => !allow || allow.has(s.class_id)).map(s => s.student_id);
    const students = stuIds.map(id => {
      const s = ix.student.get(id); const marks = {}; const seq = [];
      perQuiz.forEach(({ q, scored }) => { const a = scored.find(x => x.attempt.student_id === id); if (a && a.score !== null) { marks[q.quiz_id] = { score_pct: pct(a.score), correct: a.correct, out_of: a.total }; seq.push(a.score); } });
      const last2 = seq.slice(-3);
      const declining = last2.length === 3 && last2[2] < last2[1] && last2[1] < last2[0];
      const assigned = perQuiz.filter(x => expectedStudents(data, x.q.quiz_id, [s.class_id]).some(e => e.student_id === id)).length;
      const lastU = [...quizzes].reverse().map(q => (ix.usageByStudent.get(id) || []).find(u => u.period_end_quiz_id === q.quiz_id)).find(Boolean);
      const lastMin = lastU ? (lastU.learning_chat_min || 0) + (lastU.ai_practice_min || 0) : null;
      const badges = computeBadges(seq, assigned, lastMin, cfg); const goal = studentGoal(seq.length ? seq[seq.length - 1] : null, lastMin, cfg);
      return { badges, goal, quizzes_assigned: assigned, student_id: id, student_name: s.student_name, class_id: s.class_id, class_name: (ix.cls.get(s.class_id) || {}).class_name || null, marks, quizzes_taken: seq.length, first_score_pct: pct(seq[0] ?? null), latest_score_pct: pct(seq.length ? seq[seq.length - 1] : null), change_since_first_pct: seq.length > 1 ? round((seq[seq.length - 1] - seq[0]) * 100, 1) : null, declining_twice: declining, below_pass_latest: seq.length ? seq[seq.length - 1] < cfg.passMark : null };
    }).sort((a, b) => (a.class_name || '').localeCompare(b.class_name || '') || a.student_name.localeCompare(b.student_name));

    // d) learning time (Learning Chat + AI-Guided Practice) vs results, per quiz period
    const learning = quizzes.map(q => {
      const per = (data.learning_usage || []).filter(u => u.period_end_quiz_id === q.quiz_id && (!allow || allow.has((ix.student.get(u.student_id) || {}).class_id)));
      const pq = perQuiz.find(x => x.q.quiz_id === q.quiz_id);
      const pts = per.map(u => { const a = pq.scored.find(x => x.attempt.student_id === u.student_id); const m = (u.learning_chat_min || 0) + (u.ai_practice_min || 0); return { student_id: u.student_id, student_name: (ix.student.get(u.student_id) || {}).student_name, chat: u.learning_chat_min, practice: u.ai_practice_min, minutes: m, score: a && a.score !== null ? a.score : null }; });
      const withS = pts.filter(p => p.score !== null); const users = withS.filter(p => p.minutes > 0), non = withS.filter(p => p.minutes === 0);
      const r = pearson(withS.map(p => p.minutes), withS.map(p => p.score)); const sl = slope(withS.map(p => p.minutes), withS.map(p => p.score * q.total_questions));
      return {
        quiz_id: q.quiz_id, title: q.title, quiz_date: q.quiz_date, has_data: per.length > 0,
        learning_chat_min_total: round(sum(per.map(u => u.learning_chat_min || 0)), 2), ai_practice_min_total: round(sum(per.map(u => u.ai_practice_min || 0)), 2),
        students_using: pts.filter(p => p.minutes > 0).length, students_with_data: pts.length,
        users_average_score_pct: pct(mean(users.map(p => p.score))), non_users_average_score_pct: pct(mean(non.map(p => p.score))),
        correlation_minutes_vs_score: round(r, 2), extra_correct_answers_per_hour: sl === null ? null : round(sl * 60, 2),
        link: !pts.some(p => p.minutes > 0) ? (per.length ? 'nobody used it in this period' : 'no learning data') : r === null ? 'not enough data' : Math.abs(r) < 0.15 ? 'no clear link' : r > 0 ? (r < 0.3 ? 'weak positive link' : r < 0.5 ? 'moderate positive link' : 'strong positive link') : (r > -0.3 ? 'weak negative link' : 'negative link'),
        points: pts.map(p => ({ ...p, score_pct: pct(p.score) }))
      };
    });

    // e) alerts for the teacher
    const alerts = [];
    const dec = students.filter(s => s.declining_twice); if (dec.length) alerts.push({ code: 'declining', message: `${dec.length} student(s) scored lower in each of the last 2 quizzes.`, students: dec.map(s => s.student_name) });
    const low = students.filter(s => s.below_pass_latest); if (low.length) alerts.push({ code: 'below_pass', message: `${low.length} student(s) are below ${Math.round(cfg.passMark * 100)}% on their latest quiz.`, students: low.map(s => s.student_name) });
    const stuck = topics.filter(t => t.times_tested >= 2 && t.status === 'weak'); if (stuck.length) alerts.push({ code: 'weak_topics_repeated', message: `${stuck.length} topic(s) are still weak after being tested more than once: ${stuck.slice(0, 4).map(t => t.topic).join(', ')}.` });
    const lastL = learning.filter(l => l.has_data).slice(-1)[0];
    if (lastL && lastL.students_with_data - lastL.students_using > 0) alerts.push({ code: 'no_learning_time', message: `${lastL.students_with_data - lastL.students_using} student(s) used neither Learning Chat nor AI-Guided Practice before ${lastL.title}.` });

    const last = timeline[timeline.length - 1], first = timeline[0];
    const summary = [];
    if (first && last && first !== last) summary.push(`Class average went from ${first.average_score_pct}% (${first.title}) to ${last.average_score_pct}% (${last.title}).`);
    const improving = students.filter(s => s.change_since_first_pct > 0).length, withChange = students.filter(s => s.change_since_first_pct !== null).length;
    if (withChange) summary.push(`${improving} of ${withChange} students have improved since their first quiz.`);
    if (lastL) summary.push(`Before ${lastL.title}: ${lastL.students_using} of ${lastL.students_with_data} students used Learning Chat or AI-Guided Practice — ${lastL.link} between time spent and marks.`);
    const action_plan = buildTrendPlan({ cfg, quizzes, topics, students, learning, actionStatus: (data.action_status || []).filter(a => !allow || allow.has(a.class_id)) });
    return { action_plan, meta: { class_ids: opts.classIds || null, generated_at: new Date().toISOString(), quizzes: quizzes.map(q => ({ quiz_id: q.quiz_id, title: q.title, quiz_date: q.quiz_date, total_questions: q.total_questions, is_diagnostic: !!q.is_diagnostic })) }, summary, timeline, topics, students, learning, alerts };
  }

  /* =========================================================================================
   * 5) ACTION PLAN, GROUPS, GOALS, BADGES, FOLLOW-UP — "what to do next" (rule-based)
   *    Every rule and threshold is listed in docs/METRICS.md → "Action plan".
   * ========================================================================================= */
  const round5 = x => (x === null ? null : Math.round(x / 5) * 5);
  const names = (a, n = 8) => (a.length <= n ? a.join(', ') : `${a.slice(0, n).join(', ')} and ${a.length - n} more`);
  const qList = nos => nos.map(n => 'Q' + n).join(', ');
  const planKey = (quizId, type, domain, topic) => `${quizId}|${type}|${domain || ''}|${topic || ''}`;
  const GROUPS = {
    urgent:  { label: 'Needs urgent help', label_ur: 'فوری مدد درکار', what_to_do: 'Learning Path on 2 weakest topics + 15 min AI-Guided Practice daily; peer helper.' },
    support: { label: 'Close to passing', label_ur: 'پاس ہونے کے قریب', what_to_do: 'AI-Guided Practice on their weakest topic.' },
    ontrack: { label: 'On track', label_ur: 'درست سمت میں', what_to_do: 'AI-Guided Practice on topics below 70%.' },
    strong:  { label: 'Ready for a challenge', label_ur: 'چیلنج کے لیے تیار', what_to_do: 'Harder practice; peer helpers.' }
  };

  function buildQuizPlan(ctx) {
    const { quiz, cfg, overview: o, subtopics, questions, students, notAttempted, stuTopic, usage } = ctx;
    const total = quiz.total_questions, needPass = Math.ceil(cfg.passMark * total - 1e-9);
    const rel = subtopics.filter(t => !t.low_sample && t.topic !== cfg.noTopicLabel);
    const weak = rel.filter(t => t.status === 'weak').sort((a, b) => b.students_struggling - a.students_struggling || a.pct_correct - b.pct_correct);
    const developing = rel.filter(t => t.status === 'developing').sort((a, b) => a.pct_correct - b.pct_correct);
    const focus = (weak.length ? weak : developing).slice(0, cfg.planMaxTopics);
    const strong = rel.filter(t => t.status === 'strong');
    const mis = questions.filter(q => q.misconception).sort((a, b) => a.pct_correct - b.pct_correct).slice(0, 4);
    const review = questions.filter(q => q.review_flag);
    const topicsOf = id => (stuTopic.get(id) || []).slice().sort((a, b) => a.p - b.p);

    /* --- groups by score band, each student with the topics to work on --- */
    const bandOf = s => (cfg.scoreBands.find(b => s.score_pct / 100 >= b.min && s.score_pct / 100 < b.max) || cfg.scoreBands[0]).key;
    const groups = cfg.scoreBands.map(b => ({ key: b.key, range: b.label, ...(GROUPS[b.key] || { label: b.label }), students: [] }));
    students.forEach(s => {
      const g = groups.find(x => x.key === bandOf(s)); if (!g) return;
      const wt = topicsOf(s.student_id).filter(t => t.p < cfg.studentMastered).slice(0, 2).map(t => t.topic);
      g.students.push({ student_id: s.student_id, student_name: s.student_name, score_pct: s.score_pct, correct: s.correct, out_of: s.out_of,
        more_to_pass: s.score_pct / 100 < cfg.passMark ? Math.max(1, needPass - s.correct) : 0, focus_topics: wt });
    });
    groups.forEach(g => g.students.sort((a, b) => a.score_pct - b.score_pct));
    const G = k => (groups.find(g => g.key === k) || { students: [] }).students;
    const urgent = G('urgent'), near = G('support');

    /* --- peer pairs: each learner (below pass) gets the helper (70%+) who is best on the learner's weakest topic --- */
    // helpers: students at 70%+ first; if there are not enough, students who passed (50–69%) help the students below 40%
    const helpers = [...G('strong').slice().sort((a, b) => b.score_pct - a.score_pct), ...G('ontrack').slice().sort((a, b) => b.score_pct - a.score_pct)].map(h => ({ h, n: 0, top: h.score_pct / 100 >= cfg.strongTopic }));
    const peer_pairs = [], unpaired = [];
    [...urgent, ...near].forEach(l => {
      const lt = topicsOf(l.student_id)[0];
      const pool = helpers.filter(x => x.n < cfg.peerMaxPerHelper && (x.top || l.score_pct / 100 < 0.4));
      if (!pool.length) { unpaired.push(l.student_name); return; }
      const onT = x => { const t = lt && (stuTopic.get(x.h.student_id) || []).find(y => y.topic === lt.topic); return t ? t.p : -1; };
      pool.sort((a, b) => (b.top - a.top) || onT(b) - onT(a) || a.n - b.n || b.h.score_pct - a.h.score_pct);
      const best = pool[0]; best.n++;
      peer_pairs.push({ helper_id: best.h.student_id, helper: best.h.student_name, helper_score_pct: best.h.score_pct, learner_id: l.student_id, learner: l.student_name, learner_score_pct: l.score_pct,
        topic: lt ? lt.topic : null, helper_pct_on_topic: lt && onT(best) >= 0 ? pct(onT(best)) : null, learner_pct_on_topic: lt ? pct(lt.p) : null });
    });

    /* --- learning time before this quiz (Learning Chat + AI-Guided Practice) --- */
    const byStu = new Map(students.map(s => [s.student_id, s]));
    const withUse = usage.filter(u => byStu.has(u.student_id));
    const nonUsers = withUse.filter(u => !((u.learning_chat_min || 0) + (u.ai_practice_min || 0) > 0)).map(u => byStu.get(u.student_id)).sort((a, b) => a.score_pct - b.score_pct);

    /* --- actions: short, and pointing to IqbalAI's own tools (names in cfg.toolNames) --- */
    const LP = cfg.toolNames.learningPath, PR = cfg.toolNames.practice, CH = cfg.toolNames.chat, M = cfg.practiceTargetMin;
    const A = [];
    const misByTopic = t => mis.filter(q => q.topic === t.topic && (q.domain || null) === (t.domain || null));
    const misNote = q => { const v = q.versions.find(x => x.misconception) || q.versions[0]; return `Q${q.question_no}: ${v.top_wrong_option.pct}% chose ${v.top_wrong_option.option} (correct ${v.correct_option})`; };
    focus.forEach(t => {
      const whole = t.students ? t.students_struggling / t.students >= cfg.wholeClassShare : true;
      const target = Math.max(cfg.weakTopic * 100, Math.min(cfg.strongTopic * 100, round5(t.pct_correct + 25)));
      const tm = misByTopic(t);
      const steps = [`Re-explain with ${qList(t.question_nos)}, then assign ${LP} (${whole ? 'whole class' : `${t.students_struggling} students below`}) + ${M} min ${PR}.`];
      if (tm.length) steps.push(`Mistake ${tm.map(misNote).join('; ')} → students ask ${CH} why.`);
      A.push({ type: 'reteach', key: planKey(quiz.quiz_id, 'reteach', t.domain, t.topic), title: `${t.topic} — ${t.pct_correct}% correct`, mode: whole ? 'whole_class' : 'small_group',
        why: `${t.students_struggling} of ${t.students} students below 50%.`, steps, topic: t.topic, domain: t.domain, questions: t.question_nos,
        students: whole ? [] : t.struggling_students.map(s => ({ student_id: s.student_id, student_name: s.student_name, note: `${s.correct}/${s.out_of}` })),
        target_pct: target, success_check: `${target}%+ on this topic next time.` });
    });
    const otherMis = mis.filter(q => !focus.some(t => t.topic === q.topic && (t.domain || null) === (q.domain || null)));
    if (otherMis.length) A.push({ type: 'misconceptions', key: planKey(quiz.quiz_id, 'misconceptions'), title: 'Common mistakes',
      why: otherMis.map(misNote).join('; ') + '.', steps: [`Go over ${qList(otherMis.map(q => q.question_no))}; students ask ${CH} why their answer is wrong.`],
      questions: otherMis.map(q => q.question_no), students: [], success_check: 'Fewer than 15% choose the same wrong answer next time.' });
    if (urgent.length) A.push({ type: 'support_urgent', key: planKey(quiz.quiz_id, 'support_urgent'), title: `${urgent.length} student(s) below 40%`, why: 'Need the most help.',
      steps: [`${LP} on their 2 weakest topics (shown by name) + 15 min ${PR} daily.`],
      students: urgent.map(s => ({ student_id: s.student_id, student_name: s.student_name, note: s.focus_topics.join(', ') })), success_check: 'Half of them reach 40%+ next time.' });
    if (near.length) A.push({ type: 'support_near', key: planKey(quiz.quiz_id, 'support_near'), title: `${near.length} student(s) close to passing`,
      why: `Each needs only ${Math.min(...near.map(s => s.more_to_pass))}–${Math.max(...near.map(s => s.more_to_pass))} more correct answer(s).`,
      steps: [`${PR} on their weakest topic (shown by name).`],
      students: near.map(s => ({ student_id: s.student_id, student_name: s.student_name, note: `needs ${s.more_to_pass} more · ${s.focus_topics[0] || ''}`.replace(/ · $/, '') })), success_check: 'All of them 50%+ next time.' });
    if (nonUsers.length) {
      const below = nonUsers.filter(s => s.score_pct / 100 < cfg.passMark);
      A.push({ type: 'learning_time', key: planKey(quiz.quiz_id, 'learning_time'), title: `${nonUsers.length} student(s) did not use IqbalAI`,
        why: `No ${CH} or ${PR} before this quiz${below.length ? `; ${below.length} of them scored below 50%` : ''}.`,
        steps: [`Ask them to start their ${LP} and do ${M} min of ${PR} this week.`],
        students: nonUsers.map(s => ({ student_id: s.student_id, student_name: s.student_name, note: `${s.score_pct}%` })), success_check: `Everyone ${M}+ min before the next quiz.` });
    }
    if (peer_pairs.length) A.push({ type: 'peer_helpers', key: planKey(quiz.quiz_id, 'peer_helpers'), title: 'Peer helpers',
      why: `${peer_pairs.length} pair(s)${unpaired.length ? `; ${unpaired.length} student(s) without a helper stay with you` : ''}.`,
      steps: ['Helper explains one question; learner solves the next alone.'], students: [], pairs: peer_pairs, success_check: 'Learners improve on the paired topic.' });
    const also = [];
    if (o.fast_finishers.length) also.push(`Too fast (guessing?): ${names(o.fast_finishers.map(f => f.student_name), 5)}.`);
    if (o.responses && o.unanswered_responses / o.responses >= cfg.blankShareAlert) also.push(`${pct(o.unanswered_responses / o.responses)}% answers blank — a guess beats a blank.`);
    if (notAttempted.length) also.push(`Missed the quiz (give a make-up): ${names(notAttempted.map(s => s.student_name), 5)}.`);
    if (review.length) also.push(`Check answer key: ${qList(review.slice(0, 4).map(q => q.question_no))}${review.length > 4 ? '…' : ''}.`);
    if (also.length) A.push({ type: 'also', key: planKey(quiz.quiz_id, 'also'), title: 'Also check', why: '', steps: also, students: [], success_check: '' });
    A.forEach((a, i) => { a.priority = i + 1; a.students = a.students || []; a.questions = a.questions || []; });

    /* --- targets for the next quiz --- */
    const avgT = o.average_score_pct === null ? null : Math.min(100, round5(o.average_score_pct + cfg.targetAverageGain));
    const goals = [
      { key: 'class_average', label: 'Class average', current: o.average_score_pct, target: avgT, unit: '%', better: 'higher' },
      { key: 'passed', label: `Students scoring ${Math.round(cfg.passMark * 100)}%+`, current: o.passed, target: o.passed + near.length + Math.floor(urgent.length / 3), out_of: o.students_attempted, unit: 'students', better: 'higher' },
      { key: 'below_40', label: 'Students below 40%', current: urgent.length, target: Math.floor(urgent.length / 2), unit: 'students', better: 'lower' }
    ];
    if (o.participation_pct !== null && o.participation_pct < 100) goals.push({ key: 'participation', label: 'Students taking the quiz', current: o.students_attempted, target: o.students_expected, out_of: o.students_expected, unit: 'students', better: 'higher' });
    focus.forEach(t => { const a = A.find(x => x.type === 'reteach' && x.topic === t.topic); goals.push({ key: 'topic', label: t.topic, current: t.pct_correct, target: a.target_pct, unit: '%', better: 'higher' }); });

    /* --- 5-day plan: one line per day --- */
    const rt = A.filter(a => a.type === 'reteach');
    const days = [{ focus: 'Share results', activities: [`Assign ${LP} on weak topics.`] }];
    rt.forEach(a => days.push({ focus: a.topic, activities: [`Re-explain + ${PR}.`] }));
    while (days.length < 4) days.push({ focus: 'Groups', activities: [urgent.length ? `You: students below 40%. Others: ${PR}.` : `Peer pairs; others ${PR}.`] });
    days.splice(4);
    days.push({ focus: 'Re-check', activities: [`Quick re-check; review ${PR} minutes.`] });
    const week_plan = days.map((d, i) => ({ day: i + 1, ...d }));

    const headline = rt.length ? `Focus: ${rt.map(a => a.topic).join(', ')}.${urgent.length ? ` ${urgent.length} student(s) need urgent help.` : ''}` : (A.length ? `Focus: ${A[0].title}.` : `The class did well — move on and keep ${PR} going.`);
    return { headline, goals, actions: A, week_plan, groups, peer_pairs, unpaired };
  }

  /* --- badges: rewards for progress, effort and attendance --- */
  const BADGES = {
    improver:   { icon: '🚀', label: 'Big Improver',      label_ur: 'بڑی بہتری' },
    comeback:   { icon: '🔁', label: 'Comeback',          label_ur: 'شاندار واپسی' },
    consistent: { icon: '🎯', label: 'Consistent',        label_ur: 'مستقل مزاج' },
    star:       { icon: '⭐', label: 'Star Score',        label_ur: 'نمایاں کارکردگی' },
    practice:   { icon: '💪', label: 'Practice Champion', label_ur: 'مشق کا چیمپئن' },
    attendance: { icon: '📅', label: 'Never Missed',      label_ur: 'ہمیشہ حاضر' }
  };
  function computeBadges(seq, assigned, latestMinutes, cfg) {
    const out = []; const add = (k, reason, reason_ur) => out.push({ key: k, ...BADGES[k], reason, reason_ur });
    const n = seq.length, last = seq[n - 1], prev = seq[n - 2];
    if (n >= 2 && (last - prev) * 100 >= cfg.improverPoints) add('improver', `+${round((last - prev) * 100, 1)} points since the previous quiz`, `پچھلے کوئز سے ${round((last - prev) * 100, 1)} پوائنٹس بہتر`);
    if (n >= 2 && prev < cfg.passMark && last >= cfg.passMark) add('comeback', `passed after being below ${Math.round(cfg.passMark * 100)}%`, `${Math.round(cfg.passMark * 100)}% سے کم کے بعد پاس`);
    if (n >= 3 && seq.slice(-3).every(x => x >= cfg.passMark)) add('consistent', `${Math.round(cfg.passMark * 100)}%+ in the last 3 quizzes`, `آخری 3 کوئز میں ${Math.round(cfg.passMark * 100)}% یا زیادہ`);
    if (n && last >= cfg.starScore) add('star', `${pct(last)}% in the latest quiz`, `تازہ ترین کوئز میں ${pct(last)}%`);
    if (latestMinutes !== null && latestMinutes >= cfg.practiceTargetMin) add('practice', `${round(latestMinutes, 1)} minutes of Learning Chat + AI-Guided Practice before the latest quiz`, `تازہ ترین کوئز سے پہلے ${round(latestMinutes, 1)} منٹ مشق`);
    if (assigned >= 3 && n === assigned) add('attendance', `took all ${assigned} quizzes`, `تمام ${assigned} کوئز دیے`);
    return out;
  }
  function studentGoal(latestScore, latestMinutes, cfg) {
    return {
      next_quiz_target_pct: latestScore === null ? Math.round(cfg.passMark * 100) : Math.min(100, Math.max(Math.round(cfg.passMark * 100), round5(latestScore * 100 + cfg.targetStudentGain))),
      weekly_practice_target_min: Math.max(cfg.practiceTargetMin, latestMinutes ? Math.min(cfg.practiceTargetMin * 2, round5(latestMinutes + 10)) : 0),
      last_period_practice_min: latestMinutes
    };
  }

  /* --- class-level plan across quizzes + "did it work?" follow-up --- */
  function buildTrendPlan(ctx) {
    const { cfg, quizzes, topics, students, learning, actionStatus } = ctx;
    const done = new Map(actionStatus.filter(a => a.status === 'done').map(a => [a.action_key, a]));
    const follow_up = [];
    topics.forEach(t => {
      if (t.topic === cfg.noTopicLabel) return;
      const pts = quizzes.map(q => ({ q, v: t.by_quiz[q.quiz_id] })).filter(x => x.v);
      pts.forEach((x, i) => {
        const key = planKey(x.q.quiz_id, 'reteach', t.domain, t.topic); const d = done.get(key);
        if (status3(x.v.pct_correct / 100, cfg) !== 'weak' && !d) return;
        const nx = pts[i + 1]; const change = nx ? round(nx.v.pct_correct - x.v.pct_correct, 1) : null;
        const verdict = !nx ? 'not tested again yet' : nx.v.pct_correct >= cfg.strongTopic * 100 ? 'now strong' : change >= cfg.improverPoints ? 'improved' : change <= -cfg.improverPoints ? 'worse' : 'no real change';
        follow_up.push({ topic: t.topic, domain: t.domain, action_key: key, weak_quiz_id: x.q.quiz_id, weak_quiz_title: x.q.title, before_pct: x.v.pct_correct,
          after_quiz_id: nx ? nx.q.quiz_id : null, after_quiz_title: nx ? nx.q.title : null, after_pct: nx ? nx.v.pct_correct : null, change_pts: change, verdict, retaught: !!d, done_at: d ? d.done_at || null : null });
      });
    });
    const tested = follow_up.filter(f => f.change_pts !== null);
    const avgCh = l => (l.length ? round(mean(l.map(f => f.change_pts)), 1) : null);
    const follow_up_summary = { retaught_topics: tested.filter(f => f.retaught).length, retaught_avg_change_pts: avgCh(tested.filter(f => f.retaught)), other_topics: tested.filter(f => !f.retaught).length, other_avg_change_pts: avgCh(tested.filter(f => !f.retaught)), actions_marked_done: done.size };

    const LP = cfg.toolNames.learningPath, PR = cfg.toolNames.practice, CH = cfg.toolNames.chat;
    const A = [];
    const stuck = topics.filter(t => t.topic !== cfg.noTopicLabel && t.times_tested >= 2 && t.status === 'weak');
    if (stuck.length) A.push({ type: 'spiral_revision', title: 'Still weak after 2+ quizzes', why: `${names(stuck.map(t => `${t.topic} (${t.latest_pct_correct}%)`), 4)}.`,
      steps: [`Re-assign ${LP}; keep them in weekly ${PR}.`], topics: stuck.map(t => t.topic) });
    const notWorking = follow_up.filter(f => f.retaught && (f.verdict === 'no real change' || f.verdict === 'worse'));
    if (notWorking.length) A.push({ type: 'change_approach', title: 'Re-teaching has not worked yet', why: `${names(notWorking.map(f => `${f.topic} (${f.before_pct}% → ${f.after_pct}%)`), 4)}.`,
      steps: ['Open the quiz page → ✨ AI suggestions for another way to explain it.', `Re-assign ${LP}.`], topics: notWorking.map(f => f.topic) });
    const latestWeak = follow_up.filter(f => f.verdict === 'not tested again yet');
    if (latestWeak.length) A.push({ type: 'retest', title: 'Re-test in the next quiz', why: `${names(latestWeak.map(f => f.topic), 4)}.`,
      steps: ['Add 1–2 questions on each to the next quiz.'], topics: latestWeak.map(f => f.topic) });
    const dec = students.filter(s => s.declining_twice);
    if (dec.length) A.push({ type: 'declining', title: `${dec.length} student(s) dropped twice in a row`, why: '',
      steps: [`Check their ${LP} progress; send the report card home.`], students: dec.map(s => ({ student_id: s.student_id, student_name: s.student_name })) });
    const L = learning.filter(l => l.has_data).slice(-1)[0];
    if (L && L.students_using > 0) {
      const gap = L.users_average_score_pct !== null && L.non_users_average_score_pct !== null ? round(L.users_average_score_pct - L.non_users_average_score_pct, 1) : null;
      const non = L.points.filter(p => !(p.minutes > 0));
      if (gap !== null && gap >= 5) A.push({ type: 'learning_works', title: 'IqbalAI practice is paying off', why: `Users ${L.users_average_score_pct}% vs non-users ${L.non_users_average_score_pct}% (${L.title}).`,
        steps: [`${cfg.practiceTargetMin} min/week of ${PR} for everyone, starting with the students below.`], students: non.map(p => ({ student_id: p.student_id, student_name: p.student_name })) });
      else A.push({ type: 'learning_quality', title: 'Make practice time count', why: `${L.students_using} of ${L.students_with_data} used IqbalAI, but ${L.link} with marks.`,
        steps: [`Practise weak topics via ${LP} (not random topics); ask ${CH} about wrong answers.`], students: non.map(p => ({ student_id: p.student_id, student_name: p.student_name })) });
    }
    const winners = students.filter(s => (s.badges || []).some(b => b.key === 'improver' || b.key === 'comeback'));
    if (winners.length) A.push({ type: 'celebrate', title: 'Celebrate improvers', why: '', steps: ['Announce their badges in class.'], students: winners.map(s => ({ student_id: s.student_id, student_name: s.student_name })) });
    A.forEach((a, i) => { a.priority = i + 1; a.students = a.students || []; a.topics = a.topics || []; });
    return { headline: A.length ? `${A.slice(0, 3).map(a => a.title).join(' · ')}` : 'No issues across quizzes — keep going.', actions: A, follow_up, follow_up_summary };
  }

  /* --- prompt for the optional "AI suggestions" button (sent by the backend to IqbalAI's model) --- */
  function aiSuggestionPrompt(quizResult, opts = {}) {
    const lang = opts.language === 'ur' ? 'Urdu (keep maths terms and formulas in English)' : 'English';
    const weakT = quizResult.class_picture.weak_areas.slice(0, 3);
    const qs = quizResult.questions;
    const ctx = {
      quiz: quizResult.meta.title, class_average_pct: quizResult.overview.average_score_pct, students: quizResult.overview.students_attempted,
      weak_topics: weakT.map(t => ({ topic: t.topic, domain: t.domain, pct_correct: t.pct_correct, questions: qs.filter(q => q.topic === t.topic).map(q => ({ no: q.question_no, text: q.versions[0].text, correct: q.versions[0].correct_option, pct_correct: q.pct_correct, common_wrong: q.versions[0].top_wrong_option })) })),
      misconceptions: qs.filter(q => q.misconception).slice(0, 4).map(q => ({ no: q.question_no, topic: q.topic, text: q.versions[0].text, correct: q.versions[0].correct_option, note: q.misconception_note }))
    };
    return {
      system: 'You are an experienced mathematics teacher trainer in Pakistan (Matric / Class 9). Give short, practical classroom advice a busy teacher can use tomorrow. Use only the data given; do not invent student results.',
      user: `Quiz results for one class are below as JSON. Reply in ${lang} as JSON with this shape:\n{"topics":[{"topic":"","why_students_struggle":"","how_to_teach_it":"","worked_example":"","practice_questions":["","",""]}],"misconceptions":[{"question_no":0,"what_students_think":"","how_to_correct_it":""}],"general_tip":""}\nKeep each text under 60 words. Use LaTeX between $ signs for maths.\n\nDATA:\n${JSON.stringify(ctx)}`,
      context: ctx
    };
  }

  /* --- one-page report card text for a student and their parents (English + Urdu) --- */
  function reportCardText(r, cfg) {
    const latest = [...r.quizzes].reverse().find(q => q.took);
    const en = [], ur = [];
    if (latest) {
      en.push(`${r.student.student_name} got ${latest.correct} of ${latest.out_of} correct (${latest.score_pct}%) in ${latest.title}.`);
      ur.push(`${r.student.student_name} نے ${latest.title} میں ${latest.out_of} میں سے ${latest.correct} سوالات درست کیے (${latest.score_pct}%)۔`);
      const need = Math.ceil(cfg.passMark * latest.out_of - 1e-9) - latest.correct;
      if (need > 0) { en.push(`Needs ${need} more correct answer(s) to pass.`); ur.push(`پاس ہونے کے لیے ${need} مزید درست جوابات درکار ہیں۔`); }
      if (latest.strong_topics.length) { en.push(`Good at: ${latest.strong_topics.join(', ')}.`); ur.push(`مضبوط موضوعات: ${latest.strong_topics.join('، ')}۔`); }
      if (latest.weak_topics.length) { const t = latest.weak_topics.slice(0, 3).map(x => x.topic); en.push(`Practise first in Learning Path: ${t.join(', ')}.`); ur.push(`پہلے Learning Path میں ان موضوعات کی مشق کریں: ${t.join('، ')}۔`); }
      else { en.push('No weak topic in the latest quiz — try harder questions next.'); ur.push('تازہ ترین کوئز میں کوئی کمزور موضوع نہیں — اب مشکل سوالات کی مشق کریں۔'); }
      if (latest.fast_finisher) { en.push('Finished very quickly — slow down and check every answer.'); ur.push('کوئز بہت جلدی ختم کیا — جلدی نہ کریں اور ہر جواب دوبارہ چیک کریں۔'); }
    }
    en.push(`Goal for the next quiz: ${r.goal.next_quiz_target_pct}% or more.`); ur.push(`اگلے کوئز کا ہدف: ${r.goal.next_quiz_target_pct}% یا اس سے زیادہ۔`);
    en.push(`Weekly goal: ${r.goal.weekly_practice_target_min} minutes of AI-Guided Practice${r.goal.last_period_practice_min !== null ? ` (last period: ${round(r.goal.last_period_practice_min, 1)} min)` : ''}.`);
    ur.push(`ہفتہ وار ہدف: AI-Guided Practice پر ${r.goal.weekly_practice_target_min} منٹ${r.goal.last_period_practice_min !== null ? ` (پچھلی مدت میں ${round(r.goal.last_period_practice_min, 1)} منٹ)` : ''}۔`);
    const missed = r.quizzes.filter(q => !q.took).length;
    if (missed) { en.push(`Missed ${missed} quiz(zes) — please speak to the teacher about a make-up.`); ur.push(`${missed} کوئز میں غیر حاضر — براہِ کرم دوبارہ کوئز کے لیے استاد سے رابطہ کریں۔`); }
    return { en, ur, parent_note_en: 'Parents: please encourage your child to practise for 15 minutes every day and ask them what they learned.', parent_note_ur: 'والدین سے گزارش ہے کہ بچے کو روزانہ 15 منٹ مشق کی ترغیب دیں اور پوچھیں کہ آج کیا سیکھا۔' };
  }

  /* =========================================================================================
   * 3) TEACHER HOME — the teacher's classes and the quiz cards (latest first)
   * ========================================================================================= */
  function teacherHome(data, teacherId, opts = {}) {
    const classes = (data.classes || []).filter(c => c.teacher_id === teacherId);
    return { teacher: (data.teachers || []).find(t => t.teacher_id === teacherId) || null, classes: classes.map(c => classHome(data, c.class_id, opts)) };
  }

  /** One class and its quiz cards (latest first). Use this when the dataset holds one class. */
  function classHome(data, classId, opts = {}) {
    const cfg = { ...DEFAULT_CONFIG, ...(opts.config || {}) };
    return [(data.classes || []).find(c => c.class_id === classId) || { class_id: classId, class_name: classId }].map(c => {
        const qids = (data.quiz_assignments || []).filter(a => a.class_id === c.class_id).map(a => a.quiz_id);
        const quizzes = (data.quizzes || []).filter(q => qids.includes(q.quiz_id)).sort((a, b) => String(b.quiz_date).localeCompare(String(a.quiz_date))).map(q => {
          const { scored } = quizAttempts(data, q.quiz_id, [c.class_id], cfg); const sc = scored.filter(s => s.score !== null).map(s => s.score);
          return { quiz_id: q.quiz_id, title: q.title, quiz_date: q.quiz_date, is_diagnostic: !!q.is_diagnostic, students_attempted: sc.length, students_expected: expectedStudents(data, q.quiz_id, [c.class_id]).length, average_score_pct: pct(mean(sc)), pass_rate_pct: pct(ratio(sc.filter(x => x >= cfg.passMark).length, sc.length)) };
        });
        return { class_id: c.class_id, class_name: c.class_name, students: (data.students || []).filter(s => s.class_id === c.class_id).length, quizzes };
      })[0];
  }

  /* =========================================================================================
   * 4) STUDENT REPORT — one student across all quizzes (opened from any list)
   * ========================================================================================= */
  function studentReport(data, studentId, opts = {}) {
    const cfg = { ...DEFAULT_CONFIG, ...(opts.config || {}) }; const ix = index(data); const s = ix.student.get(studentId);
    if (!s) throw new Error(`Unknown student ${studentId}`);
    const t = classTrends(data, { classIds: [s.class_id], config: cfg }); const row = t.students.find(x => x.student_id === studentId);
    const quizzes = t.meta.quizzes.map(q => {
      const { scored } = quizAttempts(data, q.quiz_id, [s.class_id], cfg); const a = scored.find(x => x.attempt.student_id === studentId);
      const u = (data.learning_usage || []).find(x => x.student_id === studentId && x.period_end_quiz_id === q.quiz_id);
      const strongT = a && a.complete ? [...groupBy(a.items, i => topicKey(i.q.domain, i.q.topic)).entries()].filter(([k, l]) => k.split('\u0001')[1] && l.filter(i => i.correct).length / l.length >= cfg.studentMastered).map(([k]) => k.split('\u0001')[1]) : [];
      const weak = a && a.complete ? [...groupBy(a.items, i => topicKey(i.q.domain, i.q.topic)).entries()].map(([k, l]) => ({ topic: k.split('\u0001')[1] || cfg.noTopicLabel, correct: l.filter(i => i.correct).length, out_of: l.length })).filter(x => x.correct / x.out_of < cfg.studentStruggling) : [];
      return { ...q, took: !!a, score_pct: a ? pct(a.score) : null, correct: a ? a.correct : null, out_of: a ? a.total : null, time_taken_min: a ? a.attempt.time_taken_min ?? null : null, fast_finisher: a ? a.fast : null, weak_topics: weak, strong_topics: strongT, learning_chat_min: u ? u.learning_chat_min : null, ai_practice_min: u ? u.ai_practice_min : null };
    });
    const out = { student: { ...s, class_name: (ix.cls.get(s.class_id) || {}).class_name || null }, summary: row, quizzes, goal: row.goal, badges: row.badges };
    out.report_card = reportCardText(out, cfg);
    return out;
  }

  return { DEFAULT_CONFIG, quizAnalytics, classTrends, teacherHome, classHome, studentReport, aiSuggestionPrompt, BADGES, _internal: { buildQuizPlan, computeBadges, studentGoal, planKey, mean, median, stdev, pearson, slope, scoreAttempt, index } };
});
