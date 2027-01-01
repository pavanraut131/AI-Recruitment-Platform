# 0015 · Scores from verified requirement verdicts
**Status:** accepted (E7-09, 2027-01-01)  ·  **Date:** 2026-12-29

## Context
Every upload to a campaign is scored by one model call that returns a 0–100 number in five parts: skills 40, experience 30, projects 15, education 10, writing 5.

- **The model receives the candidate's identity.** It gets the extracted profile, with name, email, phone, links, schools and graduation years.
- **It rewards prestige and style.** The education part rewards "institution quality", and the writing part rewards how the resume reads.
- **Nothing it writes is checked.** Strengths and weaknesses are free text.
- **Nothing is kept.** No model or prompt version is stored, and rescoring overwrites the score.

An agency can't defend such a score to its client, to a candidate who asks why, or under the EU AI Act. Recruitment systems are high-risk there (Annex III 4(a)), with logging (Art. 12) and human oversight (Art. 14) to show.

E8 built another way of judging, for the rediscovery agent:
- a brief parsed from the job description;
- a verdict per must-have and nice-to-have (met, partial, missing) with quotes;
- a code check that every quote is in the candidate's text.

On the golden set with Gemini it reached 96% verdict accuracy with no false met, and 99% quote validity ([agent eval](../evals/agent-2026-12-29.md)).

## Decision
Scores of uploads use the agent's verdict model ([E7 spec](../specs/EPIC-07-defensible-scores.md) §5–6):

- **Each campaign has a brief,** parsed once per version of its description, which uploads and the agent both judge against.
- **The model gets passages of the resume with no identity in them.** It gives a verdict per judged requirement with quotes.
- **Code keeps a quote only if** it is in the cited passage and in the resume's text. A met or partial verdict with no valid quote becomes "no evidence" and counts for nothing.
- **Code computes the score:** `100 × (0.70 × must + 0.20 × nice + 0.10 × years)`, each part the share of verified verdicts. A strong match needs every must-have met or partial.
- **Every score is a row,** with model, prompt version, brief version, verdicts and tokens; append-only.

## Alternatives considered
- **Keep the five-part score and add quotes to each part.** This is the smallest change on screen. But experience points and writing quality have no quote to check, so "no evidence" would be everywhere or the check would be weakened. Prestige and style stay in the score. Uploads and the agent would judge the same campaign two ways.
- **Ask the model for the verdicts and the score together.** One number the model chooses can't be explained by the verdicts beside it, and it changes between calls even when the verdicts don't.
- **Verify quotes against the extracted profile only,** as the agent does. A quote of the model's own paraphrase would pass, and A1 promises the quote is in the CV.

## Consequences
- **The score explains itself:** a recruiter sees which must-have holds it down, and a near-miss list falls out of the verdicts.
- **The same verdicts always give the same score,** and a change of weights is a code change, tested.
- **Uploads and the agent share** one prompt, one quote check and one brief per campaign, so there is one thing to evaluate and keep safe.
- **Older scores can't be compared** with new ones directly. They stay labelled until rescored, which spends quota.
- **Paraphrased extraction costs evidence:** quotes of passages that don't match the resume text are dropped. The scoring eval measures how often.
- **To watch:** the brief's quality now decides every score in a campaign. It is shown to recruiters, and a wrong parse is one edit away from fixed.

## Implementation notes (E7-01 to E7-09)
- **One quote check** (`app.modules.ai.evidence`, E7-01) serves scoring and the agent. For scoring a quote must be in the cited passage and, normalised, in the resume's text, less the punctuation at its edges (a passage ends each line as a sentence).
- **The brief** is a versioned row per campaign (`campaign_briefs`, E7-02), read when the role, description or skills change, under a lock so concurrent uploads read it once. It falls back to a brief built from the required skills when the model can't be reached, so no upload waits on it.
- **The passages** are `talent.build_chunks` in scoring mode (E7-03): no name, contact details, links, education dates, protected-attribute or address sentences, and no summary. The skills passage is the resume's own lines that name a skill, because a quote of the extraction's reordered list was rarely in the resume. E7-09 fixed its de-duplication: a dated job line already in an experience passage was given again without its years.
- **The score** is `hiring.scoring.compute_score`, pure; every judged requirement is stored, a skipped one as `missing` (E7-05). Each score is a row of `application_assessments` (append-only), with the brief version, model, prompt version, tokens and who asked for a rescore.
- **Hidden text never reaches the model** (E7-04): `pdf.read_pdf` leaves out invisible text, with a background check so white text on a dark shape stays; the integrity record flags it and instructions aimed at the AI. Resumes stored earlier are checked before they reach a model again.
- **People decide** (E7-06 to E7-08): every human action is an `application_events` row; a person's category is kept beside the AI's; disagreement is computed from both; owners and admins read it all in the decision log; blind review hides identity in the API until a recorded reveal.
- **Measured** (E7-09, [scoring eval](../evals/scoring-2027-01-01.md)) on `gemini-3.5-flash-lite`: recall@10 1.00 on three golden briefs; every strong match relevant; no identity in any passage; every integrity twin right. The weights (70 / 20 / 10) and cut-offs (75 / 50 / 25 with the must-have rule) are confirmed: no other option changed the ranking or the strong matches.
- **The consequence foreseen above, measured:** 21% of quotes were in the passage but not in the resume's text and were dropped, so only 6 of 17 relevant People reached a strong match. The experience passages are built from the extraction, which restructures and rewords each job. The next step is to build them from the resume's own lines, as the skills passage is (backlog).
