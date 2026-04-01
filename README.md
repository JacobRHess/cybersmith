# Cybersmith

AI-powered cybersecurity education platform. Teaching thinking, not tricks.

## Quick Start

```bash
pip install fastapi uvicorn anthropic
python run.py
```

Open **http://localhost:8000** in your browser.

Without an API key, the platform runs in **demo mode** with pre-written responses. For live AI tutoring:

```bash
export ANTHROPIC_API_KEY='sk-ant-...'
python run.py
```

## What This Is

Cybersmith teaches cybersecurity through reasoning, not memorization. Learners develop security intuition by identifying trust boundaries, predicting where systems fail, and building a vocabulary for discussing security — all guided by an AI tutor that adapts to their level.

The platform covers 5 lessons across 2 modules:

**Module 1 — Foundations**
- Lesson 1: How Web Applications Actually Break *(trust boundaries, assumptions)*
- Lesson 2: When Assumptions Fail *(the expectation gap, observing failures)*
- Lesson 3: The Shape of Failures *(three failure families: What, Who, When)*

**Module 2 — Patterns**
- Lesson 4: Where Meaning Gets Made *(data interpretation, the meaning pipeline)*
- Lesson 5: Naming What We See *(SQL injection, XSS, CSRF, IDOR — earned through understanding)*

## Architecture

```
cybersmith/
├── run.py                  # Entry point
├── requirements.txt
├── backend/
│   └── server.py           # FastAPI — API, AI engine, session management
├── frontend/
│   └── index.html          # Single-page app
├── data/
│   ├── ai_tutor_core.json  # Shared AI identity and constraints
│   ├── lessons/
│   │   ├── lesson_001.json  # Full lesson with AI guidance per step
│   │   ├── lesson_002.json
│   │   ├── lesson_003.json
│   │   ├── lesson_004.json
│   │   └── lesson_005.json
│   └── profiles/           # Session persistence (created at runtime)
└── docs/                   # Design documents
```

## How It Works

1. **Frontend** sends learner interactions to the backend via REST API
2. **Backend** assembles a system prompt from `ai_tutor_core.json` + current lesson step's AI behavior rules + adaptive layer
3. **Claude API** responds with contextual, pedagogically appropriate feedback
4. **Session persistence** saves progress to disk — survives page refreshes and server restarts

## Security

- Input validation with Pydantic field validators and regex patterns
- Rate limiting (30 req/min per IP)
- Session TTL (24 hours) with automatic cleanup
- Prompt injection neutralization
- CSP, X-Frame-Options, X-Content-Type-Options headers
- Internal AI prompts stripped from client-facing responses
- Swagger/ReDoc docs disabled in production

## Design Philosophy

Vulnerability names (SQL injection, XSS, CSRF) are intentionally withheld until Lesson 5. Learners first build pattern recognition through Lessons 1-4, then discover that the patterns they've been learning have industry names. This produces deeper understanding than definition-first approaches.

The AI tutor never gives answers — it asks questions, validates reasoning, and gently redirects. Each lesson step includes detailed behavioral guidance: what to celebrate, how to handle confusion, when to push deeper, and what to never say.

---

Built on the principle: *The best security education teaches thinking, not tricks.*
