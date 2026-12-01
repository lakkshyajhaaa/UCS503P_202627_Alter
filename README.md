# AI Twin

### A personal digital replica that learns how you think, how you behave, and what you want to achieve.

AI Twin is an intelligent personal system that builds a continuously evolving representation of an individual by learning from their **memories, preferences, decisions, habits, goals, and behavioral patterns**.

Unlike a conventional AI assistant, AI Twin does not simply answer questions. It aims to understand the individual behind the interaction — remembering what happened, identifying behavioral patterns, predicting likely decisions, and adapting recommendations around the user's real-life constraints.

---

## The Idea

Most AI assistants answer:

> "What would be a good thing to do?"

AI Twin attempts to answer:

> "What would be the best thing for you to do, given who you are, what you want, and how you actually behave?"

The system continuously follows this loop:

```text
          USER GOAL
              |
              v
      OBSERVE BEHAVIOR
              |
              v
      BEHAVIORAL MODEL
              |
              v
       PREDICT & OPTIMIZE
              |
              v
       ADAPT / INTERVENE
              |
              v
             USER
              |
              +------> Feedback & new behavior
                              |
                              v
                         LEARN AGAIN
```

The Twin becomes increasingly useful as it learns more about the individual.

---

# Core Capabilities

## 1. Personal Memory

The Twin maintains persistent memory about the user rather than treating every interaction independently.

### Semantic Memory

"What does the user know or prefer?"

* Skills
* Interests
* Preferences
* Goals
* Important facts
* Long-term information

### Episodic Memory

"What happened?"

* Events
* Experiences
* Projects
* Previous conversations
* Past decisions

### Behavioral Memory

"How does the user behave?"

* Habits
* Productive periods
* Common distractions
* Recurring choices
* Decision patterns
* Routine deviations

Users should be able to view, correct, update, and delete stored memories.

---

# 2. Dynamic User Model

The Twin maintains a continuously evolving model of the individual.

It attempts to understand:

```text
             USER MODEL
                  |
      +-----------+-----------+
      |           |           |
      v           v           v
 Preferences    Goals      Knowledge
      |           |           |
      +-----------+-----------+
                  |
                  v
              Behaviors
                  |
                  v
               Patterns
                  |
                  v
              Decisions
```

The model is not static. New interactions and observed behavior can modify the Twin's understanding of the user.

---

# 3. Decision Simulation

One of the key capabilities of AI Twin is:

## "What Would I Do?"

The user can provide a hypothetical situation.

For example:

> "Should I spend my weekend working on my project or attend this event?"

The Twin analyzes relevant past decisions, preferences, goals, and behavioral patterns to estimate the user's likely choice.

Example:

```text
Predicted choice
→ Work on the project

Confidence
→ 74%

Relevant factors
→ Similar decisions in the past
→ Current project deadline
→ User's stated priorities
→ Previous behavior in similar situations
```

The system distinguishes between:

**Prediction**

> "You would probably choose X."

and

**Recommendation**

> "I recommend that you choose X."

The goal is to model the user rather than simply provide generic advice.

---

# 4. Adaptive Goal Optimization

The Twin does not only understand what the user wants. It learns **how to help the user achieve it**.

A user can define a goal such as:

* Prepare for an examination
* Learn a new skill
* Exercise regularly
* Build a project
* Improve sleep
* Write consistently
* Complete a long-term task

The Twin considers:

* Existing schedule
* Commitments
* Habits
* Productive periods
* Distractions
* Historical adherence
* Personal preferences
* Goal priorities

It then creates an adaptive plan around the user's actual life.

### Example

Suppose a user wants to prepare for an important examination.

The Twin discovers:

```text
High concentration       → Morning
Low productivity          → Late evening
Exercise                  → Usually 6 PM
Messages                  → Frequently arrive around 10:30 PM
Task adherence            → Low immediately after classes
```

Instead of generating a generic timetable, the Twin can adapt the user's schedule around these patterns.

The same system can be applied to students, professionals, athletes, creators, entrepreneurs, or anyone pursuing a long-term goal.

---

# 5. Behavioral Pattern Detection

The system analyzes historical activity to identify patterns such as:

* When the user is most productive
* When distractions occur
* Which tasks are frequently postponed
* Which habits are consistently maintained
* Which schedules lead to higher adherence
* Which interventions work
* Which environments negatively affect productivity

For example:

```text
Observation:
User completes 82% of tasks scheduled before 12 PM.

Observation:
User completes only 39% of tasks scheduled after 9 PM.

Inference:
Morning scheduling has significantly higher adherence.

Adaptation:
Move high-priority tasks toward morning.
```

The system continuously evaluates whether an intervention actually worked.

---

# 6. Learning From Outcomes

The Twin should not assume that every recommendation is correct.

It observes outcomes and updates its model.

```text
Recommendation
      |
      v
User behavior
      |
      v
Was it followed?
      |
      v
Was the outcome successful?
      |
      v
Update behavioral model
      |
      v
Improve future recommendations
```

This creates a feedback loop where the Twin gradually learns:

> **What works for this particular person.**

---

# System Architecture

The proposed architecture is modular so that individual AI and software components can be independently developed, tested, and replaced.

```text
                        USER
                         |
                         v
                +-----------------+
                |   Client / UI   |
                +--------+--------+
                         |
                         v
                +-----------------+
                | Interaction API |
                +--------+--------+
                         |
              +----------+----------+
              |                     |
              v                     v
      +---------------+     +---------------+
      | Input / Data  |     | Goal Manager  |
      | Processing    |     |               |
      +-------+-------+     +-------+-------+
              |                     |
              +----------+----------+
                         |
                         v
              +-----------------------+
              |     MEMORY SYSTEM     |
              |                       |
              | Semantic              |
              | Episodic              |
              | Behavioral            |
              +----------+------------+
                         |
                         v
                +-----------------+
                | Retrieval Engine|
                +--------+--------+
                         |
          +--------------+--------------+
          |              |              |
          v              v              v
    +-----------+  +------------+  +------------+
    | User Model|  | Behavioral |  | Knowledge  |
    |           |  | Analytics  |  | Graph      |
    +-----+-----+  +-----+------+  +-----+------+
          |              |               |
          +--------------+---------------+
                         |
                         v
                +-----------------+
                |   Twin Engine   |
                |                 |
                | Prediction      |
                | Reasoning       |
                | Optimization    |
                +--------+--------+
                         |
                         v
                +-----------------+
                | Adaptation Layer|
                +--------+--------+
                         |
                         v
              Personalized Output
                         |
                         +------> Feedback
```

---

# Technical Direction

AI Twin will **not depend on a direct hosted LLM API**.

The architecture will instead use a modular combination of:

### AI / ML

* Local or open-weight models where permitted
* Sentence embeddings
* Natural Language Processing
* Classification
* Clustering
* Recommendation algorithms
* Behavioral prediction
* Time-series analysis

### Memory & Retrieval

* Vector search
* Semantic retrieval
* Metadata filtering
* Memory ranking
* Knowledge graphs

### Backend

* Python
* FastAPI

### Frontend

* React / Next.js

### Data

* PostgreSQL
* pgvector or a vector database
* Optional graph database

### ML / NLP

* PyTorch
* Scikit-learn
* spaCy
* Sentence Transformers

### Infrastructure

* Git & GitHub
* Docker
* Automated testing
* CI/CD

The AI layer will remain replaceable so that different models and algorithms can be evaluated independently.

---

# Development Roadmap

## Phase 1 — Research & Requirements

* Define system scope
* Study existing personal AI systems
* Define memory architecture
* Define behavioral model
* Identify evaluation metrics
* Finalize system architecture

**Milestone:** Requirements and architecture specification.

---

## Phase 2 — Memory System

Build:

* User profile
* Data ingestion
* Semantic memory
* Episodic memory
* Memory storage
* Retrieval system
* Memory management interface

**Milestone:** Persistent personal memory.

---

## Phase 3 — User Modeling

Implement:

* Preference extraction
* Behavioral data processing
* Pattern detection
* User profile updates
* Confidence scores

**Milestone:** Dynamic user model.

---

## Phase 4 — Twin Engine

Implement:

* Context-aware retrieval
* Personalized responses
* Decision simulation
* Evidence-based predictions

**Milestone:** Functional AI Twin.

---

## Phase 5 — Adaptive Goal Optimization

Implement:

* Goal definition
* Schedule modeling
* Constraint detection
* Habit analysis
* Productivity pattern detection
* Schedule optimization
* Intervention tracking

**Milestone:** Twin that actively adapts around the user's goals.

---

## Phase 6 — Evaluation

* Build evaluation dataset
* Test memory retrieval
* Test behavioral prediction
* Test decision prediction
* Measure adaptation effectiveness
* Analyze failure cases

**Milestone:** Quantitatively evaluated Twin.

---

## Phase 7 — Final Integration

* UI refinement
* Performance optimization
* Security
* Testing
* Documentation
* Deployment
* Final demonstration

**Milestone:** Final AI Twin.

---

# Evaluation

A major goal is to determine whether AI Twin actually becomes a better representation of its user.

## Memory Retrieval

Measure:

* Precision
* Recall
* Top-K retrieval accuracy

## Preference Prediction

Compare:

```text
Twin prediction
      vs.
Actual user preference
```

## Decision Prediction

Test the Twin on historical or controlled decisions where the actual user decision is known.

Measure:

* Accuracy
* Confidence calibration
* Prediction consistency

## Behavioral Adaptation

Measure whether recommendations actually improve outcomes.

For example:

```text
Before adaptation
Task adherence → 45%

After adaptation
Task adherence → 72%
```

## User Feedback

Evaluate:

* Personalization
* Relevance
* Accuracy
* Usefulness
* Trust
* Consistency

---

# Privacy & Ethics

AI Twin deals with highly personal information, making privacy a fundamental design requirement.

The system will aim to provide:

* User-controlled memory
* Memory editing and deletion
* Transparent evidence for predictions
* Clear distinction between facts and inferences
* Secure data storage
* Minimal data collection
* Explicit consent for behavioral tracking

The Twin should never represent an inference as a confirmed fact.

For example:

```text
Known:
"You usually exercise at 6 PM."

Inferred:
"You appear to prefer exercising in the evening."

Prediction:
"You are likely to exercise at 6 PM today."
```

These three states must remain distinguishable.

---

# Future Possibilities

The initial project will focus on a single-user AI Twin, but the architecture can eventually support:

### Multimodal Twin

Learn from:

* Text
* Images
* Audio
* Documents
* Calendar/activity data

### Temporal Twin

Understand how the user changes over months and years.

> "Your interests have shifted significantly over the last six months."

### Environmental Intelligence

Understand how external factors influence behavior:

* People
* Locations
* Time
* Workload
* Social activity
* Deadlines

### Predictive Twin

Predict:

* Preferences
* Decisions
* Task completion
* Habit adherence
* Potential distractions

### Twin Simulation

Simulate how the user's digital representation would respond to different situations.

---

# Project Goal

AI Twin is an attempt to move from:

> **AI that knows things**

to:

> **AI that knows you.**

The objective is not to create another chatbot.

It is to build a system that can:

**Remember → Understand → Predict → Adapt → Learn**

and continuously develop a more useful digital representation of its user.

---

# Implemented Local System Documentation (Phases 1–6)

**Status:** Complete (Local Execution Ready)  
**Primary Stack:** FastAPI + SQLAlchemy (SQLite) + `sentence-transformers/all-MiniLM-L6-v2` + scikit-learn + Vanilla HTML/CSS/JS  
**Preserved Dataset:** `671` original memories (`663` synthetic episodic schedule logs spanning `2026-09-01` to `2026-10-30`, `7` semantic rules, `1` behavioral note) with `671` stored 384-dimensional MiniLM embeddings.

---

## System Architecture

```text
Browser UI (code/landing/)
  ├── Auth Pages (/auth/sign-in, /auth/sign-up) -> /api/login, /api/register, /api/logout
  ├── Shared Client Core (/app/app-common.js)  -> Unified Nav, JWT Bearer Auth, XSS Escaping
  └── FastAPI API & Static Server (code/src/main.py)
        ├── auth_routes.py      (bcrypt hashing, HS256 JWT auth, ADMIN_EMAILS RBAC)
        ├── app_routes.py       (private memories, goals, knowledge graph, timeline, insights, export)
        ├── retrieval.py        (all-MiniLM-L6-v2 semantic cosine retrieval + user isolation)
        ├── embeddings.py       (384-d MiniLM loader, cache, DB backfill, offline fallback)
        ├── prediction.py       (hybrid decision prediction + objective gating + abstention)
        ├── profiling.py        (recency-weighted behavioral profile + preference learning)
        ├── feedback_routes.py  (deduplicated feedback, contradiction check, outcome verification)
        ├── calendar.py/.py     (Google OAuth 2.0, Fernet encryption, DB OAuthState nonces, TTL cache)
        ├── proactive.py/.py    (non-overlapping daily plan, recommendations, AP/thread reminders)
        ├── ml_pipeline.py      (ModelRegistry versioning, promotion gating, safe rollback)
        └── evaluation.py       (dataset audit, chronological 60/20/20 split, 5-model benchmark)
```

---

## Database Schema Overview (`code/src/alter_db.sqlite`)

- **Core Baseline (Preserved):** `memories`, `simulation_logs`
- **Phase 1 Auth, Calendar & Feedback:** `users`, `oauth_tokens` (Fernet-encrypted `encrypted_access_token` & `encrypted_refresh_token`), `feedback`
- **Phase 2 Semantic Embeddings & Isolation:** `memory_embeddings` (384-dim vectors keyed by `(memory_id, model_name)`), `memory_ownership` (per-user isolation for private memories)
- **Phase 3 Behavioral Profiling & ML Registry:** `user_preferences`, `user_profiles`, `prediction_records`, `model_registry` (extended in Phase 5 with `dataset_version`, `feature_config`, `limitations`, `is_personalized`)
- **Phase 4 Proactive Routine & Local Reminders:** `proactive_recommendations`, `daily_plans`, `proactive_reminders`
- **Phase 5 ML Evaluation:** `evaluation_runs`
- **Phase 6 Persistent OAuth State & Goals:** `oauth_states` (expiring single-use DB nonces), `user_goals`

---

## Semantic Memory, Profiling & Context-Aware Prediction

1. **MiniLM Semantic Embeddings:** `code/src/embeddings.py` encodes queries and memories locally with `sentence-transformers/all-MiniLM-L6-v2` (384-dim unit vectors stored in `memory_embeddings`). If HuggingFace weights are unavailable offline without cache, a deterministic hash fallback ensures non-crashing degraded operation and reports `fallback_used=True`.
2. **User Isolation:** Shared baseline memories (`671` rows without `memory_ownership` entries) are readable in baseline views, while all user-created memories, feedback, goals, preferences, predictions, plans, reminders, and calendar tokens are scoped strictly by `user_id`. Users cannot mutate or delete shared baseline memories.
3. **Behavioral Profiling & Feedback:** Feedback is deduplicated via SHA-256 (`dedup_hash`), checked for high-similarity contradictions (`cosine >= 0.70`), and linked to `prediction_records`. Confirmed outcomes update recency-weighted category and time-window scores (`UserProfile`), while unverified predictions remain excluded from confirmed behavior.
4. **Hybrid Prediction & Uncertainty:** `predict_decision()` combines semantic retrieval, user feedback overrides, calendar availability, user profile weights, and (when applicable) the active ML model. Semantic similarity, heuristic confidence, and ML completion probability are reported separately. Scenarios outside the episodic activity-completion objective (e.g., career relocation) withhold synthetic completion probabilities (`ml_applicability: "withheld_objective_mismatch"`), flag `unseen_category` / `low_confidence`, and abstain when evidence is weak.

---

## Machine Learning Evaluation Results (Chronological 60 / 20 / 20 Split)

- **Dataset Quality Audit (`episodic-v1-663-8f5f99e2`):** `663` chronological episodic records (`486` `incomplete_0`, `177` `completed_1`, `2.75:1` imbalance; `0` duplicates; `420` missing `energy_level` / `distraction_level` metadata excluded to avoid sparsity/post-hoc leakage). Crucially, `376 / 663` rows (`56.7%`) belong to `Routine`, `Travel`, and `Break` with **100% `incomplete_0`** labels, whereas flexible-category variance lives in `287` rows (`Academic`, `Leisure`, `Personal`, `Content`, `Skill`).
- **Benchmark Comparison (`TimeSeriesSplit(n_splits=3)` on Train `397`, selected on Validation `133`, evaluated untouched on Final Test `133`):**
  - `majority_baseline`: Val Acc `0.6992` (F1 `0.0000`) | Test Acc `0.7368` (F1 `0.0000`)
  - `logistic_regression`: Val Acc `0.9173` (F1 `0.8791`, Brier `0.0611`) | Test Acc `0.9023` (F1 `0.8434`, Brier `0.0721`)
  - `random_forest`: Val Acc `0.9173` (F1 `0.8791`, Brier `0.0637`) | Test Acc `0.9023` (F1 `0.8434`, Brier `0.0741`)
  - **`gradient_boosting` (Best Validation, Calibrated):** Val Acc `0.9248` (Bal Acc `0.9462`, F1 `0.8889`, ROC AUC `0.9704`, PR AUC `0.9291`, Brier `0.0614`) | Test Acc `0.9098` (Bal Acc `0.9296`, F1 `0.8500`, ROC AUC `0.9761`, PR AUC `0.9390`, Brier `0.0607`). On flexible categories only (`58` test rows): Test Acc `0.7931`, Test F1 `0.8500`.
  - `hist_gradient_boosting` (Calibrated): Val Acc `0.9248` (F1 `0.8837`, Brier `0.0658`) | Test Acc `0.9023` (F1 `0.8267`, Brier `0.0663`)
- **Feature Importance & Ablation:** Top permutation features are `cat_routine_travel_break` (`0.3711`), `is_fixed_commitment` (`0.3072`), and `category_completion_rate` (`0.2136`). Removing category features drops Logistic Regression accuracy from `0.9173 -> 0.7669` (Val) and `0.9023 -> 0.7820` (Test), confirming synthetic schedule dependency.
- **Personalization Policy:** Personalized feedback training stays disabled (`status: "disabled_insufficient_data"`) until verified user prediction outcomes reach the minimum readiness threshold (`20` is treated as an initial readiness threshold, not statistical sufficiency), and synthetic episodic models are permanently flagged `is_personalized = False`.

---

## Local Setup & Windows Startup Workflow

### 1. Prerequisites & Virtual Environment
Use the existing Python 3.11 virtual environment (do **not** install into global system Python):
```powershell
.venv\Scripts\python.exe --version
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Environment Configuration (`.env`)
Copy `.env.example` to `.env` in the repository root and configure:
```powershell
# Generate JWT_SECRET:
.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
# Generate separate ENCRYPTION_KEY:
.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
Set `ADMIN_EMAILS=your-admin@example.com` to grant administrative access to `/api/ml/evaluate`, `/api/ml/train`, `/api/ml/models`, `/api/ml/rollback`, and `/api/embeddings/backfill` (when unset, admin routes deny all users with `403`).

### 3. Database Migrations (Idempotent & Non-Destructive)
All migrations create timestamped SQLite backups and preserve the 671 original memories and embeddings:
```powershell
.venv\Scripts\python.exe scripts\migrate_006_phase6_final.py
```

### 4. Start the Local Server
The application starts cleanly even without Google Calendar credentials and without an active trained ML model:
```powershell
.\scripts\start_local.ps1
# Or directly:
.venv\Scripts\python.exe -m uvicorn code.src.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` in your browser.

### 5. Google Calendar OAuth Setup (Optional)
1. In Google Cloud Console, enable the **Google Calendar API**.
2. Create an **OAuth 2.0 Web Application** Client ID.
3. Add the **exact** Authorized Redirect URI:
   `http://localhost:8000/api/auth/google/callback`
4. Place `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` into `.env`, restart the server, sign in on **Account & Calendar** (`/app/settings/account/index.html`), and click **Connect Google Calendar**.
5. Creating calendar events requires explicit `confirmed=true` user confirmation and performs overlap/duplicate detection.

### 6. Optional Controlled ML Initialization
To run the Phase 5 benchmark and register/activate the synthetic episodic baseline locally:
```powershell
.venv\Scripts\python.exe scripts\init_local_ml.py --promote
```
*(Or sign in with an email listed in `ADMIN_EMAILS` and click **Benchmark & Promote Best** on `/app/decisions/prediction-accuracy/index.html`.)*

---

## Security Architecture Summary
- **Separate Secrets:** `JWT_SECRET` (HS256 token signing) and `ENCRYPTION_KEY` (Fernet token encryption) are strictly validated to be distinct.
- **Persistent OAuth State:** Google OAuth uses a signed state JWT + HttpOnly cookie + persistent SQLite `oauth_states` table enforcing single-use consumption and 10-minute expiration.
- **Access Control & Headers:** Strict per-user ownership checks, default-deny admin endpoints (`ADMIN_EMAILS`), explicit `CORS_ORIGINS`, defensive HTTP headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`), safe path-confined model artifact loading, and DOM HTML escaping (`AlterApp.esc`) across frontend pages.

---

## Known Limitations & Future Improvements
- **Synthetic Episodic Dataset:** The 663 episodic logs come from a synthetic student routine where fixed blocks (`Routine`, `Travel`, `Break`) always fail (`incomplete_0`); genuine personalization activates only after real verified user outcomes accumulate.
- **Local OAuth Testing:** Live Google OAuth token exchange requires supplying real `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` credentials in `.env` and completing Google consent in a browser.
- **Future Work:** Multi-week real-user study logging genuine verified outcomes, personalized transfer learning over user feedback history, and richer recurring calendar rule support.

---

## Troubleshooting
- **Module shadowing (`code` / `calendar`):** Always start commands from the repository root (`d:\UCS503P_202627_Alter-master\UCS503P_202627_Alter-master`) using `.venv\Scripts\python.exe -m uvicorn code.src.main:app` rather than running inside `code/src/`.
- **403 on ML Admin Buttons:** Ensure the logged-in user's email is listed in `ADMIN_EMAILS` inside `.env` and restart `uvicorn`.
- **Google Calendar `503` Error:** Expected when `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` are unset; schedule planning and reminders continue functioning using local schedule analysis.

