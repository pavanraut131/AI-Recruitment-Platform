# 0015 · Scores from verified requirement verdicts
**Status:** proposed (E7-00)  ·  **Date:** 2026-12-29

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
