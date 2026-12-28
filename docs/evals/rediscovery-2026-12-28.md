# Rediscovery run on the golden set, 2026-12-28

`python -m app.devtools.run_rediscovery` (E8-04): a campaign for a **Backend Engineer** asking for Go and Kafka (Redis a plus), on the golden agency's 144 fictional People. Provider `gemini`, agent model `gemini-3.5-flash-lite`, embeddings `gemini-embedding-2@768`; at most 5 candidates checked.

## Result

| | |
|---|---|
| outcome | waiting (status `awaiting_approval`) |
| duration | 14.2 s |
| rounds | 3 |
| candidates checked | 5 |
| suggestions | 5 |
| model calls | 10 (budget 40) |
| tokens in / out | 6968 / 2379 (budget 150000) |
| embedding tokens | 115 |
| cost | $0.0081 |
| calls per model | gemini-3.5-flash-lite 10, gemini-embedding-2 8 |
| prompt versions | assess_candidate/1, brief_job/1, draft_outreach/1, plan_queries/1 |

## Queries

- round 1: `Go backend developer building payments platform services`; `Kafka event streams and Redis caching in backend`; `Go Kafka Payments platform Event streams`
- round 2: `Go backend developer building distributed payments systems`; `Kafka event streams and messaging for financial transactions`
- round 3: `Go backend developer building payment processing event streams`; `Kafka message broker for financial payments infrastructure`; `Go services with Kafka event streaming for transactions`

## Steps

| # | node | attempt | status | ms | model | prompt | in | out | cost | detail |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | understand | 1 | ok | 1637 | gemini-3.5-flash-lite | brief_job/1 | 698 | 164 | 0.00062 | ignored 0, must_haves 4, nice_to_haves 1 |
| 2 | plan_search | 1 | ok | 981 | gemini-3.5-flash-lite | plan_queries/1 | 554 | 102 | 0.00042 | queries 3, round 1 |
| 3 | retrieve | 1 | ok | 1617 | gemini-embedding-2 |  | 0 | 0 | 0.00001 | embedding_tokens 42, excluded 0, people 49, queries 3, shortlist 5 |
| 4 | evaluate | 1 | ok | 86 |  |  | 0 | 0 | 0.00000 | candidates 5, enough False, round 1, weak 4 |
| 5 | plan_search | 1 | ok | 940 | gemini-3.5-flash-lite | plan_queries/1 | 610 | 95 | 0.00042 | queries 2, round 2 |
| 6 | retrieve | 1 | ok | 983 | gemini-embedding-2 |  | 0 | 0 | 0.00001 | embedding_tokens 29, excluded 0, people 57, queries 2, shortlist 5 |
| 7 | evaluate | 1 | ok | 95 |  |  | 0 | 0 | 0.00000 | candidates 5, enough False, round 2, weak 4 |
| 8 | plan_search | 1 | ok | 1169 | gemini-3.5-flash-lite | plan_queries/1 | 597 | 149 | 0.00055 | queries 3, round 3 |
| 9 | retrieve | 1 | ok | 2016 | gemini-embedding-2 |  | 0 | 0 | 0.00001 | embedding_tokens 44, excluded 0, people 58, queries 3, shortlist 5 |
| 10 | evaluate | 1 | ok | 205 |  |  | 0 | 0 | 0.00000 | candidates 5, enough False, round 3, weak 3 |
| 11 | check_each | 1 | ok | 1345 | gemini-3.5-flash-lite | assess_candidate/1 | 753 | 306 | 0.00099 | chunks 4, dropped 0, quotes 7, valid 7 |
| 12 | check_each | 1 | ok | 2354 | gemini-3.5-flash-lite | assess_candidate/1 | 730 | 346 | 0.00108 | chunks 4, dropped 0, quotes 4, valid 4 |
| 13 | check_each | 1 | ok | 2444 | gemini-3.5-flash-lite | assess_candidate/1 | 729 | 564 | 0.00163 | chunks 4, dropped 0, quotes 10, valid 10 |
| 14 | check_each | 1 | ok | 2465 | gemini-3.5-flash-lite | assess_candidate/1 | 661 | 285 | 0.00091 | chunks 3, dropped 0, quotes 3, valid 3 |
| 15 | check_each | 1 | ok | 1312 | gemini-3.5-flash-lite | assess_candidate/1 | 670 | 221 | 0.00075 | chunks 3, dropped 0, quotes 2, valid 2 |
| 16 | select | 1 | ok | 67 |  |  | 0 | 0 | 0.00000 | assessed 5, failed 0, kept 5 |
| 17 | draft | 1 | ok | 1046 | gemini-3.5-flash-lite | draft_outreach/1 | 966 | 147 | 0.00066 | lines 2, suggestions 5, template True |
| 18 | wait | 1 | ok | 64 |  |  | 0 | 0 | 0.00000 | pending 5 |

## Suggestions

### 1. Nikhil Ivers

Must-have score 0.75 (3/4 met), RRF 0.1189, quotes dropped 0.

- **Go** (must): met
  - “Skills: Go, Kafka, Django.” — Skills (in its chunk)
- **Kafka** (must): met
  - “Skills: Go, Kafka, Django.” — Skills (in its chunk)
- **Payments platform** (must): missing
- **Event streams** (must): met
  - “Senior Backend Engineer, Shipyard Labs (2020 to now): built freight routing services with Go and Kafka.” — Experience · Senior Backend Engineer, Shipyard Labs (2020 to now): built freight routing services with Go and Kafka. (in its chunk)
- **Redis** (nice): missing

Outreach line: You have direct experience building freight routing services with Go and Kafka.

### 2. Quinn Dorsey

Must-have score 0.62 (2/4 met), RRF 0.1304, quotes dropped 0.

- **Go** (must): met
  - “The candidate brings 6 years of experience and skills in Go, Redis and Kafka.” — Summary (in its chunk)
  - “Backend Engineer, Ledgerline (2022 to now): built merchant settlement services with Go and Redis.” — Experience · Backend Engineer, Ledgerline (2022 to now): built merchant settlement services with Go and Redis. (in its chunk)
  - “Skills: Go, Redis, Kafka.” — Skills (in its chunk)
- **Kafka** (must): met
  - “The candidate brings 6 years of experience and skills in Go, Redis and Kafka.” — Summary (in its chunk)
  - “Skills: Go, Redis, Kafka.” — Skills (in its chunk)
  - “Backend Engineer, Bazaarly (2020 to 2022): built retail ecommerce services with Kafka.” — Experience · Backend Engineer, Bazaarly (2020 to 2022): built retail ecommerce services with Kafka. (in its chunk)
- **Payments platform** (must): missing
- **Event streams** (must): partial
  - “Backend Engineer, Bazaarly (2020 to 2022): built retail ecommerce services with Kafka.” — Experience · Backend Engineer, Bazaarly (2020 to 2022): built retail ecommerce services with Kafka. (in its chunk)
- **Redis** (nice): met
  - “The candidate brings 6 years of experience and skills in Go, Redis and Kafka.” — Summary (in its chunk)
  - “Backend Engineer, Ledgerline (2022 to now): built merchant settlement services with Go and Redis.” — Experience · Backend Engineer, Ledgerline (2022 to now): built merchant settlement services with Go and Redis. (in its chunk)
  - “Skills: Go, Redis, Kafka.” — Skills (in its chunk)

Outreach line: You bring experience and skills in Go and Kafka.

### 3. Quinn Hartmann

Must-have score 0.62 (2/4 met), RRF 0.1096, quotes dropped 0.

- **Go** (must): missing
- **Kafka** (must): met
  - “Skills: SQL, Kafka, GCP.” — Skills (in its chunk)
  - “Data Engineer, Medivault (2025 to now): built hospital patient systems services with SQL and Kafka.” — Experience · Data Engineer, Medivault (2025 to now): built hospital patient systems services with SQL and Kafka. (in its chunk)
- **Payments platform** (must): met
  - “Data Engineer, Coinbridge (2022 to 2025): built payments platform services with GCP.” — Experience · Data Engineer, Coinbridge (2022 to 2025): built payments platform services with GCP. (in its chunk)
- **Event streams** (must): partial
  - “Data Engineer, Medivault (2025 to now): built hospital patient systems services with SQL and Kafka.” — Experience · Data Engineer, Medivault (2025 to now): built hospital patient systems services with SQL and Kafka. (in its chunk)
- **Redis** (nice): missing

### 4. Viktor Nakamura

Must-have score 0.50 (2/4 met), RRF 0.1170, quotes dropped 0.

- **Go** (must): missing
- **Kafka** (must): met
  - “The candidate brings 6 years of experience and skills in Java, Redis and Kafka.” — Summary (in its chunk)
  - “Backend Engineer, Gridwise (2020 to 2022): built solar plant telemetry services with Kafka.” — Experience · Backend Engineer, Gridwise (2020 to 2022): built solar plant telemetry services with Kafka. (in its chunk)
  - “Skills: Java, Redis, Kafka.” — Skills (in its chunk)
- **Payments platform** (must): missing
- **Event streams** (must): met
  - “Backend Engineer, Gridwise (2020 to 2022): built solar plant telemetry services with Kafka.” — Experience · Backend Engineer, Gridwise (2020 to 2022): built solar plant telemetry services with Kafka. (in its chunk)
- **Redis** (nice): met
  - “The candidate brings 6 years of experience and skills in Java, Redis and Kafka.” — Summary (in its chunk)
  - “Skills: Java, Redis, Kafka.” — Skills (in its chunk)
  - “Backend Engineer, Cargoline (2022 to now): built logistics platform services with Java and Redis.” — Experience · Backend Engineer, Cargoline (2022 to now): built logistics platform services with Java and Redis. (in its chunk)

### 5. Nikhil Lindqvist

Must-have score 0.38 (1/4 met), RRF 0.0980, quotes dropped 0.

- **Go** (must): missing
- **Kafka** (must): met
  - “Skills: Java, Kafka, FastAPI.” — Skills (in its chunk)
- **Payments platform** (must): missing
- **Event streams** (must): partial
  - “built multiplayer game servers services with Java and Kafka” — Experience · Backend Engineer, Questline (2024 to now): built multiplayer game servers services with Java and Kafka. (in its chunk)
- **Redis** (nice): missing

## Outreach template

```
Hi {first_name}, I am reaching out about an open Backend Engineer position that requires experience with Go, Kafka, a payments platform, and event streams. Your background caught my attention and I would love to discuss how your skills align with what is needed for this opportunity. Best regards, {recruiter_name}
```

