# Student Performance Reports

The Admin Console exposes **Reports → Student Performance** to Super Admins and to the limited Admin role. The form shows Test date and Assessment; an end date and individual students are under More filters. The cohort is fixed to `default` in the UI.

This deployment serves one school (`SCHOOL_NAME` in `app/utils/schools.py`, currently "Modernage") and has no study groups: every student with a submitted, classified attempt is in the report. The `student_study_group_*` tables still exist in the database but nothing reads or writes them.

## Assessment and attempt selection

`assessment_report_classifications` explicitly maps an assessment to `Baseline` or `FollowUp` within a cohort. It does not infer study type from the platform-wide first quiz. A cohort can have one Baseline; FollowUps carry a positive admin-controlled order.

If preview has no rows, it distinguishes no submitted attempts from unclassified assessments. These diagnostics contain counts only and do not expose additional student data.

Date inputs are Pakistan dates (`Asia/Karachi`). The start is inclusive at local midnight and the end is inclusive through the next local midnight. For each student and assessment, the latest submitted attempt in that window is used. Results, topic rows, and answer rows all come from that same attempt.

With **All tests created on selected date**, both the assessment's Pakistan creation date and the attempt's Pakistan submission date must fall inside the selected window. This prevents a late retake of an older weekly quiz from entering the current test-day report. When an admin explicitly selects an assessment, the selection is authoritative and only attempt submission dates are restricted; this intentionally supports reporting late retakes for that assessment. The exported `Test Date` remains the attempt submission date.

One quiz title on one day gives one workbook named `FollowUp_YYYY-MM-DD.xlsx` or `Baseline_YYYY-MM-DD.xlsx` (same-titled copies from several classes are merged). More than one workbook is downloaded as a ZIP. Each workbook has one sheet, one row per student per question, and can be uploaded to the Analytics dashboard as it is.

## Excel mapping and metric rules

| Excel field | Database source or calculation |
|---|---|
| Student Name, Email | `users.full_name`/`username`, `useremail` |
| School | `SCHOOL_NAME` |
| Test Type | `assessment_report_classifications.test_type` |
| Test Date | `assessment_attempts.submitted_at` converted to Pakistan date |
| Test Name | `assessments.title` |
| Total Questions | count of attempt answers with a stored `is_correct` outcome |
| Correct Answers / Incorrect | stored `attempt_answers.is_correct`; existing grading remains authoritative |
| Percentage | Correct / Total as a numeric Excel percentage; blank if no graded answers |
| Minutes Taken | `(submitted_at - started_at) / 60`; blank if either timestamp is unreliable |
| System Usage Time (Minutes) | sum of `tutor_daily_usage.active_ms` in the selected window; this tracks AI Tutor heartbeat time, not all platform time; blank when no tracking row exists |
| Days Active | distinct Pakistan dates with positive AI Tutor usage or a submitted assessment in the selected window |
| Last Active Date | latest qualifying activity date in the selected window |
| Activities Completed | count of submitted assessment attempts in the selected window |
| Topic Scores | stored graded answers grouped by `questions.topic_id`; missing topic metadata is not invented |
| Answers | attempt question order, question text/options, selected option and stored grading outcome |

The preview surfaces missing duration, grading, topic, question, and usage information. Missing usage is blank rather than zero. Excel strings are forced to string cells to prevent formula injection while preserving Unicode and mathematical content.
