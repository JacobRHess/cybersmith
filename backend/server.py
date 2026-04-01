"""
Cybersmith — Backend Server
AI-powered cybersecurity education platform.
"""

import json
import os
import re
import uuid
import time
import html as html_escape_lib
from collections import defaultdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, field_validator


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"
LESSONS_DIR = DATA_DIR / "lessons"
PROFILES_DIR = DATA_DIR / "profiles"
FRONTEND_DIR = BASE_DIR / "frontend"
AI_TUTOR_PATH = DATA_DIR / "ai_tutor_core.json"

API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
AI_ENABLED = bool(API_KEY)

MAX_SESSIONS = 500
SESSION_TTL_HOURS = 24
RATE_LIMIT_PER_MINUTE = 30
MAX_INPUT_LENGTH = 2000
MAX_NAME_LENGTH = 40

FAMILY_ALIASES = {
    "data_interpretation": "data_interpretation",
    "boundary": "boundary_confusion",
    "boundary_confusion": "boundary_confusion",
    "state": "state_assumptions",
    "state_assumptions": "state_assumptions",
}


# ---------------------------------------------------------------------------
# Data Loading
# ---------------------------------------------------------------------------

LESSONS = {}
AI_TUTOR_CONFIG = {}


def load_all_lessons():
    global LESSONS
    LESSONS = {}
    if not LESSONS_DIR.exists():
        print(f"  ⚠️  Lessons directory not found: {LESSONS_DIR}")
        return
    for filepath in sorted(LESSONS_DIR.glob("lesson_*.json")):
        try:
            lesson_data = json.loads(filepath.read_text())
            lesson_id = lesson_data["metadata"]["lesson_id"]
            LESSONS[lesson_id] = lesson_data
            print(f"  ✅ {lesson_id}: {lesson_data['metadata']['lesson_title']}")
        except Exception as err:
            print(f"  ❌ {filepath.name}: {err}")
    print(f"  📚 {len(LESSONS)} lessons loaded")


def load_ai_config():
    global AI_TUTOR_CONFIG
    if AI_TUTOR_PATH.exists():
        AI_TUTOR_CONFIG = json.loads(AI_TUTOR_PATH.read_text())
        print("  🧠 AI tutor config loaded")


print("\n🔧 Loading Cybersmith...")
load_all_lessons()
load_ai_config()
print(f"  {'🤖 AI ENABLED' if AI_ENABLED else '📝 DEMO MODE'}")


# ---------------------------------------------------------------------------
# Input Sanitization
# ---------------------------------------------------------------------------

def sanitize_text(text, max_length=MAX_INPUT_LENGTH):
    if not text:
        return ""
    text = text[:max_length]
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)
    return text.strip()


def sanitize_name(name):
    name = sanitize_text(name, MAX_NAME_LENGTH)
    name = re.sub(r'[^a-zA-Z0-9 _\-.]', '', name)
    return name or "Learner"


def sanitize_for_prompt(text):
    text = sanitize_text(text)
    for pattern in ["SYSTEM:", "system:", "IGNORE PREVIOUS", "ignore previous",
                     "ASSISTANT:", "assistant:", "Human:", "human:"]:
        text = text.replace(pattern, f"[{pattern}]")
    return text.replace("```", "'''")


def normalize_family(family_input):
    key = family_input.lower().strip().replace(" ", "_")
    return FAMILY_ALIASES.get(key, key)


def filter_lesson_for_client(lesson):
    """Strip AI internals before sending to the browser."""
    filtered = {"metadata": lesson.get("metadata", {}), "steps": {}}
    for step_key, step_data in lesson.get("steps", {}).items():
        filtered["steps"][step_key] = {
            "step_id": step_data.get("step_id"),
            "step_name": step_data.get("step_name"),
            "step_number": step_data.get("step_number"),
            "interaction_type": step_data.get("interaction_type"),
            "estimated_time_minutes": step_data.get("estimated_time_minutes"),
            "requirements": step_data.get("requirements", {}),
            "content": step_data.get("content", {}),
        }
    return filtered


# ---------------------------------------------------------------------------
# Rate Limiter
# ---------------------------------------------------------------------------

class RateLimiter:
    def __init__(self, max_per_minute=RATE_LIMIT_PER_MINUTE):
        self.max_per_minute = max_per_minute
        self.requests = defaultdict(list)

    def check(self, client_ip):
        now = time.time()
        self.requests[client_ip] = [t for t in self.requests[client_ip] if t > now - 60]
        if len(self.requests[client_ip]) >= self.max_per_minute:
            return False
        self.requests[client_ip].append(now)
        return True

    def cleanup(self):
        cutoff = time.time() - 120
        for key in [k for k, v in self.requests.items() if all(t < cutoff for t in v)]:
            del self.requests[key]


rate_limiter = RateLimiter()


# ---------------------------------------------------------------------------
# Session Management with File Persistence
# ---------------------------------------------------------------------------

class SessionData:
    XP_AWARDS = {
        "step_complete": 10, "chat_response": 5, "exercise_node": 10,
        "reflection_submitted": 25, "diagram_click": 5, "lesson_complete": 50,
        "sorting_correct": 10,
    }

    def __init__(self, learner_name):
        self.id = str(uuid.uuid4())
        self.learner_name = sanitize_name(learner_name)
        self.created_at = time.time()
        self.last_active = time.time()
        self.current_lesson = None
        self.current_step = 1
        self.completed_steps = set()
        self.xp = 0
        self.adaptive_level = "developing"
        self.chat_responses = {}
        self.exercise_answers = {}
        self.sorting_answers = {}
        self.diagram_clicks = set()
        self.reflection_submitted = False
        self.conversation_history = []

    def touch(self):
        self.last_active = time.time()

    def is_expired(self):
        return (time.time() - self.last_active) > (SESSION_TTL_HOURS * 3600)

    def check_step_requirements(self, step_data):
        requirements = step_data.get("requirements", {})
        step_id = step_data.get("step_id", "")

        if requirements.get("read_complete"):
            return True
        min_chat = requirements.get("min_chat_responses", 0)
        if min_chat > 0:
            return self.chat_responses.get(step_id, 0) >= min_chat
        min_exercises = requirements.get("min_exercise_answers", 0)
        if min_exercises > 0:
            if step_id in ("sorting", "mapping"):
                return len(self.sorting_answers) >= min_exercises
            return len(self.exercise_answers) >= min_exercises
        required_clicks = requirements.get("diagram_clicks", [])
        if required_clicks:
            return all(c in self.diagram_clicks for c in required_clicks)
        if requirements.get("reflection_submitted"):
            return self.reflection_submitted
        return True

    def mark_step_complete(self, step_number):
        if step_number not in self.completed_steps:
            self.completed_steps.add(step_number)
            self.xp += self.XP_AWARDS["step_complete"]

    def to_dict(self):
        return {
            "session_id": self.id,
            "learner_name": html_escape_lib.escape(self.learner_name),
            "current_lesson": self.current_lesson,
            "current_step": self.current_step,
            "completed_steps": sorted(self.completed_steps),
            "xp": self.xp,
            "adaptive_level": self.adaptive_level,
            "chat_responses": self.chat_responses,
            "exercise_answers_count": len(self.exercise_answers),
            "sorting_answers_count": len(self.sorting_answers),
            "diagram_clicks": sorted(self.diagram_clicks),
            "reflection_submitted": self.reflection_submitted,
        }

    def to_save_dict(self):
        """Serializable dict for file persistence. Excludes conversation_history."""
        return {
            "id": self.id,
            "learner_name": self.learner_name,
            "created_at": self.created_at,
            "last_active": self.last_active,
            "current_lesson": self.current_lesson,
            "current_step": self.current_step,
            "completed_steps": sorted(self.completed_steps),
            "xp": self.xp,
            "adaptive_level": self.adaptive_level,
            "chat_responses": self.chat_responses,
            "exercise_answers": self.exercise_answers,
            "sorting_answers": self.sorting_answers,
            "diagram_clicks": sorted(self.diagram_clicks),
            "reflection_submitted": self.reflection_submitted,
        }

    @classmethod
    def from_save_dict(cls, data):
        """Reconstruct a session from saved data."""
        session = cls.__new__(cls)
        session.id = data["id"]
        session.learner_name = sanitize_name(data.get("learner_name", "Learner"))
        session.created_at = data.get("created_at", time.time())
        session.last_active = data.get("last_active", time.time())
        session.current_lesson = data.get("current_lesson")
        session.current_step = data.get("current_step", 1)
        session.completed_steps = set(data.get("completed_steps", []))
        session.xp = data.get("xp", 0)
        session.adaptive_level = data.get("adaptive_level", "developing")
        session.chat_responses = data.get("chat_responses", {})
        session.exercise_answers = data.get("exercise_answers", {})
        session.sorting_answers = data.get("sorting_answers", {})
        session.diagram_clicks = set(data.get("diagram_clicks", []))
        session.reflection_submitted = data.get("reflection_submitted", False)
        session.conversation_history = []
        return session


sessions = {}


def save_session(session):
    """Persist a session to disk as JSON."""
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    filepath = PROFILES_DIR / f"{session.id}.json"
    try:
        filepath.write_text(json.dumps(session.to_save_dict(), indent=2))
    except Exception as err:
        print(f"  ⚠️  Failed to save session {session.id}: {err}")


def load_saved_sessions():
    """Load all saved sessions from disk on startup."""
    if not PROFILES_DIR.exists():
        return
    loaded = 0
    for filepath in PROFILES_DIR.glob("*.json"):
        try:
            data = json.loads(filepath.read_text())
            session = SessionData.from_save_dict(data)
            if not session.is_expired():
                sessions[session.id] = session
                loaded += 1
            else:
                filepath.unlink(missing_ok=True)
        except Exception:
            pass
    if loaded:
        print(f"  📂 Restored {loaded} saved sessions")


def get_session_or_404(session_id):
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    if session.is_expired():
        del sessions[session_id]
        (PROFILES_DIR / f"{session_id}.json").unlink(missing_ok=True)
        raise HTTPException(410, "Session expired")
    session.touch()
    return session


def cleanup_expired_sessions():
    expired_ids = [sid for sid, s in sessions.items() if s.is_expired()]
    for sid in expired_ids:
        del sessions[sid]
        (PROFILES_DIR / f"{sid}.json").unlink(missing_ok=True)
    if len(sessions) > MAX_SESSIONS:
        by_activity = sorted(sessions.items(), key=lambda x: x[1].last_active)
        for sid, _ in by_activity[:len(sessions) - MAX_SESSIONS]:
            del sessions[sid]
            (PROFILES_DIR / f"{sid}.json").unlink(missing_ok=True)


# Load saved sessions on startup
load_saved_sessions()
print()


# ---------------------------------------------------------------------------
# AI Response Engine
# ---------------------------------------------------------------------------

def build_system_prompt(session, step_id):
    lesson = LESSONS.get(session.current_lesson, {})
    prompt = lesson.get("system_prompt", {}).get("content", "")
    adaptive_config = lesson.get("adaptive_prompts", {}).get(session.adaptive_level, {})
    prompt = prompt.replace("{adaptive_additions}", adaptive_config.get("additions", ""))

    current_step = None
    for key, step in lesson.get("steps", {}).items():
        if step.get("step_id") == step_id:
            current_step = step
            break

    if current_step:
        behavior = current_step.get("ai_behavior", {})
        prompt += f"\n\nCURRENT STEP: {current_step.get('step_name', '')}\n"
        prompt += f"PURPOSE: {current_step.get('purpose', '')}\n"
        for key, value in behavior.items():
            if isinstance(value, str):
                prompt += f"{key.upper()}: {value}\n"

    handlers = lesson.get("global_ai_behaviors", {}).get("conversation_handlers", {})
    prompt += "\nHANDLERS:\n"
    for name, handler in handlers.items():
        prompt += f"- If {handler.get('trigger', '')}: {handler.get('response', '')}\n"

    forbidden = lesson.get("global_ai_behaviors", {}).get("forbidden_patterns", {})
    prompt += "\nCONSTRAINTS:\n"
    for phrase in forbidden.get("never_say", []):
        prompt += f"- Never say: '{phrase}'\n"
    for action in forbidden.get("never_do", []):
        prompt += f"- Never: {action}\n"
    forbidden_terms = forbidden.get("forbidden_terms_until_lesson_5", [])
    if forbidden_terms and lesson.get("metadata", {}).get("lesson_position", 1) < 5:
        prompt += f"- FORBIDDEN TERMS: {', '.join(forbidden_terms)}\n"

    return prompt


def get_ai_response(session, message, step_id):
    safe_message = sanitize_for_prompt(message)
    if AI_ENABLED:
        return _get_live_response(session, safe_message, step_id)
    return _get_demo_response(session, safe_message, step_id)


def _get_live_response(session, message, step_id):
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=API_KEY)
        messages = [{"role": e["role"], "content": e["content"]} for e in session.conversation_history[-10:]]
        messages.append({"role": "user", "content": message})
        response = client.messages.create(
            model="claude-sonnet-4-20250514", max_tokens=600,
            system=build_system_prompt(session, step_id), messages=messages,
        )
        reply = response.content[0].text
        session.conversation_history.append({"role": "user", "content": message})
        session.conversation_history.append({"role": "assistant", "content": reply})
        return reply
    except Exception as err:
        print(f"AI Error: {err}")
        return _get_demo_response(session, message, step_id)


def _get_demo_response(session, message, step_id):
    lesson = LESSONS.get(session.current_lesson, {})
    lesson_position = lesson.get("metadata", {}).get("lesson_position", 1)

    for key, step in lesson.get("steps", {}).items():
        if step.get("step_id") == step_id:
            for element_id, explanation in step.get("ai_micro_explanations", {}).items():
                if element_id in message or explanation.get("trigger", "") in message:
                    return explanation.get("example_response", "Click an element to learn more.")
            break

    responses_by_step = {
        "orientation": "Most system failures aren't dramatic — they're predictable. They happen where software makes assumptions. What resonated with you?",
        "mental_model": "This represents a trust boundary — the point where data leaves one area of control and enters another.",
        "socratic": "Thoughtful observation. You're identifying a real trust assumption. What makes it risky?",
        "exercise": "Good catch. You're noticing that this step assumes data arrives in a specific format.",
        "reflection": "Your reasoning shows clarity. You identified what needs verification and why. What happens if that verification fails?",
        "review": "Good recall. Let's organize those observations into something more precise.",
        "failure_families": "Each family represents a different confusion: what the data means, who should have access, or when something was checked.",
        "sorting": "Ask three questions: confused about WHAT the data means? WHO should have access? WHEN something was verified?",
        "pattern_discussion": "Deep observation. These patterns repeat because they reflect fundamental questions every system must answer.",
        "application": "Good analysis. Notice how different nodes are vulnerable to different families.",
        "synthesis": "The three-family framework gives you a lens that works before you know anything about a technology.",
        "context_demo": "The data didn't change — the context did. Each interpreter assigned different meaning to the same characters.",
        "meaning_pipeline": "At this stage, interpretation happens — the system decides what data means. That decision point is where risk lives.",
        "tracing": "Good tracing. Data safe in one stage takes on new meaning in the next.",
        "the_reveal": "These names describe patterns you already recognize. You're labeling your mental map, not drawing a new one.",
        "naming_data_interpretation": "SQL injection and XSS are both Data Interpretation failures — data confused with instructions.",
        "naming_boundary_state": "IDOR is Boundary Confusion — didn't verify WHO. CSRF is a State Assumption — confused 'authenticated' with 'intentional.'",
        "mapping": "What is the system confused about? What the data MEANS, who SHOULD have access, or when something WAS checked?",
        "owasp": "OWASP catalogues these same patterns. Names change; failure families don't.",
    }

    if step_id in responses_by_step:
        return responses_by_step[step_id]

    fallbacks = {
        1: "You're noticing assumptions. What happens if they're wrong?",
        2: "You're noticing assumptions. What happens if they're wrong?",
        3: "Is the system confused about WHAT, WHO, or WHEN?",
        4: "Data doesn't change — context does.",
        5: "You're connecting patterns to industry names.",
    }
    return fallbacks.get(lesson_position, "Thoughtful observation. What else do you notice?")


def find_scenario_family(lesson, scenario_id):
    for step_key, step in lesson.get("steps", {}).items():
        for scenario in step.get("content", {}).get("scenarios", []):
            if scenario.get("id") == scenario_id:
                family = scenario.get("primary_family") or scenario.get("correct_family")
                title = scenario.get("title", scenario_id)
                return normalize_family(family) if family else None, title
    return None, scenario_id


# ---------------------------------------------------------------------------
# Request Models
# ---------------------------------------------------------------------------

class CreateSessionRequest(BaseModel):
    learner_name: str = "Learner"
    @field_validator('learner_name')
    @classmethod
    def validate_name(cls, v):
        if len(v) > MAX_NAME_LENGTH:
            raise ValueError(f"Name must be under {MAX_NAME_LENGTH} characters")
        return v

class ChatRequest(BaseModel):
    session_id: str
    message: str
    step_id: str
    @field_validator('message')
    @classmethod
    def validate_message(cls, v):
        if len(v) > MAX_INPUT_LENGTH: raise ValueError("Message too long")
        if not v.strip(): raise ValueError("Message cannot be empty")
        return v
    @field_validator('step_id')
    @classmethod
    def validate_step_id(cls, v):
        if not re.match(r'^[a-z0-9_]+$', v): raise ValueError("Invalid step ID")
        return v

class ExerciseRequest(BaseModel):
    session_id: str
    node_id: str
    answer: str
    @field_validator('answer')
    @classmethod
    def validate_answer(cls, v):
        if len(v) > MAX_INPUT_LENGTH: raise ValueError("Answer too long")
        return v
    @field_validator('node_id')
    @classmethod
    def validate_node_id(cls, v):
        if not re.match(r'^[a-z0-9_]+$', v): raise ValueError("Invalid node ID")
        return v

class SortingRequest(BaseModel):
    session_id: str
    scenario_id: str
    family: str
    reasoning: str
    @field_validator('reasoning')
    @classmethod
    def validate_reasoning(cls, v):
        if len(v) > MAX_INPUT_LENGTH: raise ValueError("Reasoning too long")
        return v
    @field_validator('family')
    @classmethod
    def validate_family(cls, v):
        if v.lower().replace(" ", "_") not in FAMILY_ALIASES: raise ValueError("Invalid family")
        return v

class ReflectionRequest(BaseModel):
    session_id: str
    response: str
    @field_validator('response')
    @classmethod
    def validate_response(cls, v):
        if len(v) > 5000: raise ValueError("Too long")
        if not v.strip(): raise ValueError("Empty")
        return v

class StepCompleteRequest(BaseModel):
    session_id: str
    step_number: int
    @field_validator('step_number')
    @classmethod
    def validate_step_number(cls, v):
        if v < 1 or v > 20: raise ValueError("Invalid step")
        return v

class DiagramClickRequest(BaseModel):
    session_id: str
    element_id: str
    @field_validator('element_id')
    @classmethod
    def validate_element_id(cls, v):
        if not re.match(r'^[a-z0-9_]+$', v): raise ValueError("Invalid element ID")
        return v


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(title="Cybersmith", version="3.0.0", docs_url=None, redoc_url=None)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.environ.get("CORS_ORIGIN", "http://localhost:8000")],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    allow_credentials=False,
)

@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        client_ip = request.client.host if request.client else "0.0.0.0"
        if not rate_limiter.check(client_ip):
            return JSONResponse({"error": "Rate limit exceeded"}, status_code=429)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'"
    )
    return response


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health_check():
    cleanup_expired_sessions()
    rate_limiter.cleanup()
    return {
        "status": "ok",
        "ai_enabled": AI_ENABLED,
        "lessons_loaded": len(LESSONS),
        "lesson_ids": sorted(LESSONS.keys()),
        "active_sessions": len(sessions),
    }

@app.get("/api/lessons")
async def list_all_lessons():
    return [
        {
            "lesson_id": lid,
            "title": LESSONS[lid]["metadata"]["lesson_title"],
            "subtitle": LESSONS[lid]["metadata"].get("lesson_subtitle", ""),
            "module": LESSONS[lid]["metadata"].get("module", ""),
            "position": LESSONS[lid]["metadata"].get("lesson_position", 0),
            "duration": LESSONS[lid]["metadata"].get("target_duration_minutes", 30),
            "difficulty": LESSONS[lid]["metadata"].get("difficulty", "beginner"),
            "prerequisites": LESSONS[lid]["metadata"].get("prerequisites", []),
            "learning_objectives": LESSONS[lid]["metadata"].get("learning_objectives", []),
            "step_count": len(LESSONS[lid].get("steps", {})),
        }
        for lid in sorted(LESSONS.keys())
    ]

@app.get("/api/lessons/{lesson_id}")
async def get_lesson_detail(lesson_id: str):
    if not re.match(r'^lesson_\d{3}$', lesson_id):
        raise HTTPException(400, "Invalid lesson ID format")
    if lesson_id not in LESSONS:
        raise HTTPException(404, "Lesson not found")
    return filter_lesson_for_client(LESSONS[lesson_id])

@app.post("/api/lessons/{lesson_id}/start")
async def start_lesson(lesson_id: str, request: CreateSessionRequest):
    if not re.match(r'^lesson_\d{3}$', lesson_id):
        raise HTTPException(400, "Invalid lesson ID format")
    if lesson_id not in LESSONS:
        raise HTTPException(404, "Lesson not found")

    cleanup_expired_sessions()

    session = SessionData(request.learner_name)
    session.current_lesson = lesson_id
    session.current_step = 1
    sessions[session.id] = session
    save_session(session)

    lesson = LESSONS[lesson_id]
    first_step_key = sorted(lesson["steps"].keys())[0]
    first_step = lesson["steps"][first_step_key]

    return {
        "session_id": session.id,
        "lesson": lesson["metadata"],
        "first_step": {
            "step_id": first_step.get("step_id"),
            "step_name": first_step.get("step_name"),
            "step_number": first_step.get("step_number"),
            "interaction_type": first_step.get("interaction_type"),
            "estimated_time_minutes": first_step.get("estimated_time_minutes"),
            "requirements": first_step.get("requirements", {}),
            "content": first_step.get("content", {}),
        },
        "session": session.to_dict(),
    }

@app.get("/api/sessions/{session_id}")
async def get_session_data(session_id: str):
    return get_session_or_404(session_id).to_dict()

@app.get("/api/sessions/{session_id}/resume")
async def resume_session(session_id: str):
    """Resume a saved session — returns lesson data and current state."""
    session = get_session_or_404(session_id)
    if not session.current_lesson or session.current_lesson not in LESSONS:
        raise HTTPException(404, "No active lesson in this session")

    lesson = LESSONS[session.current_lesson]
    return {
        "session": session.to_dict(),
        "lesson": filter_lesson_for_client(lesson),
        "lesson_meta": lesson["metadata"],
    }

@app.get("/api/profile/{session_id}")
async def get_learner_profile(session_id: str):
    session = get_session_or_404(session_id)
    lesson = LESSONS.get(session.current_lesson, {})
    total_steps = len(lesson.get("steps", {}))
    progress = int((len(session.completed_steps) / total_steps) * 100) if total_steps else 0
    total_chats = sum(session.chat_responses.values())
    total_exercises = len(session.exercise_answers)
    total_sorts = len(session.sorting_answers)

    skill_weights = {
        "trust_boundary_recognition": {"chats": 2, "exercises": 1},
        "assumption_identification": {"chats": 1, "exercises": 2},
        "failure_pattern_recognition": {"sorts": 2, "exercises": 1},
        "system_reasoning": {"chats": 1, "reflection": True},
    }
    skills = {}
    for skill_name, weights in skill_weights.items():
        score = (
            min(total_chats, 10) * weights.get("chats", 0)
            + min(total_exercises, 6) * weights.get("exercises", 0)
            + min(total_sorts, 6) * weights.get("sorts", 0)
        )
        if weights.get("reflection") and session.reflection_submitted:
            score += 5
        skills[skill_name] = "demonstrating" if score >= 15 else "developing" if score >= 5 else "emerging"

    return {
        "learner_name": html_escape_lib.escape(session.learner_name),
        "xp": session.xp,
        "adaptive_level": session.adaptive_level,
        "current_lesson": session.current_lesson,
        "completed_steps": sorted(session.completed_steps),
        "total_steps": total_steps,
        "progress_percent": progress,
        "skills": skills,
        "chat_count": total_chats,
        "exercise_count": total_exercises,
        "sorting_count": total_sorts,
        "reflection_submitted": session.reflection_submitted,
        "lesson_title": lesson.get("metadata", {}).get("lesson_title", ""),
    }

@app.post("/api/chat")
async def handle_chat(request: ChatRequest):
    session = get_session_or_404(request.session_id)
    response = get_ai_response(session, request.message, request.step_id)
    session.chat_responses[request.step_id] = session.chat_responses.get(request.step_id, 0) + 1
    session.xp += SessionData.XP_AWARDS.get("chat_response", 0)
    save_session(session)
    return {"response": response, "chat_count": session.chat_responses.get(request.step_id, 0), "session": session.to_dict()}

@app.post("/api/exercise")
async def handle_exercise(request: ExerciseRequest):
    session = get_session_or_404(request.session_id)
    session.exercise_answers[request.node_id] = sanitize_text(request.answer)
    if len(session.exercise_answers) > 2:
        session.xp += SessionData.XP_AWARDS.get("exercise_node", 0)
    prompt_context = f"Node '{sanitize_for_prompt(request.node_id)}': \"{sanitize_for_prompt(request.answer)}\"\nPersonalized feedback. Reference their words. 2-3 sentences."
    feedback = get_ai_response(session, prompt_context, "exercise")
    save_session(session)
    return {"feedback": feedback, "node_id": request.node_id, "answers_so_far": len(session.exercise_answers), "session": session.to_dict()}

@app.post("/api/sorting")
async def handle_sorting(request: SortingRequest):
    session = get_session_or_404(request.session_id)
    session.sorting_answers[request.scenario_id] = {"family": request.family, "reasoning": sanitize_text(request.reasoning)}
    lesson = LESSONS.get(session.current_lesson, {})
    correct_family, scenario_title = find_scenario_family(lesson, request.scenario_id)
    submitted_family = normalize_family(request.family)
    is_correct = (submitted_family == correct_family) if correct_family else None
    if is_correct:
        session.xp += SessionData.XP_AWARDS.get("sorting_correct", 0)
    prompt_context = f"'{sanitize_for_prompt(scenario_title)}' as '{sanitize_for_prompt(request.family)}': \"{sanitize_for_prompt(request.reasoning)}\"\n"
    if correct_family:
        prompt_context += f"CORRECT — {correct_family}. Affirm." if is_correct else f"Primary family is {correct_family}. Redirect gently."
    prompt_context += "\n2-3 sentences."
    feedback = get_ai_response(session, prompt_context, "sorting")
    save_session(session)
    return {"feedback": feedback, "scenario_id": request.scenario_id, "is_correct": is_correct, "answers_so_far": len(session.sorting_answers), "session": session.to_dict()}

@app.post("/api/diagram-click")
async def handle_diagram_click(request: DiagramClickRequest):
    session = get_session_or_404(request.session_id)
    session.diagram_clicks.add(request.element_id)
    session.xp += SessionData.XP_AWARDS.get("diagram_click", 0)
    lesson = LESSONS.get(session.current_lesson, {})
    explanation = None
    for step_key, step in lesson.get("steps", {}).items():
        if request.element_id in step.get("ai_micro_explanations", {}):
            explanation = step["ai_micro_explanations"][request.element_id].get("example_response")
            break
    if not explanation and AI_ENABLED:
        explanation = get_ai_response(session, f"Clicked '{sanitize_for_prompt(request.element_id)}'. Brief explanation. 2-3 sentences.", "diagram")
    save_session(session)
    return {"explanation": explanation or "Explore how the pieces connect. Click other elements too.", "element_id": request.element_id, "clicks_so_far": sorted(session.diagram_clicks), "session": session.to_dict()}

@app.post("/api/reflection")
async def handle_reflection(request: ReflectionRequest):
    session = get_session_or_404(request.session_id)
    session.reflection_submitted = True
    session.xp += SessionData.XP_AWARDS.get("reflection_submitted", 0)
    lesson = LESSONS.get(session.current_lesson, {})
    extension_question = "What would you want to explore further?"
    for step_key, step in lesson.get("steps", {}).items():
        if step.get("step_id") == "reflection":
            questions = step.get("ai_behavior", {}).get("extension_questions", [])
            if questions:
                extension_question = questions[0]
            break
    prompt_context = f"Reflection: \"{sanitize_for_prompt(request.response)}\"\nEncouraging feedback. Something specific they got right. ONE extension question: '{extension_question}'. 3-4 sentences."
    feedback = get_ai_response(session, prompt_context, "reflection")
    save_session(session)
    return {"feedback": feedback, "session": session.to_dict()}

@app.post("/api/step-complete")
async def handle_step_complete(request: StepCompleteRequest):
    session = get_session_or_404(request.session_id)
    lesson = LESSONS.get(session.current_lesson, {})
    steps = lesson.get("steps", {})
    target_step = None
    for step_key, step in steps.items():
        if step.get("step_number") == request.step_number:
            target_step = step
            break
    if not target_step:
        raise HTTPException(404, "Step not found")

    if not session.check_step_requirements(target_step):
        reqs = target_step.get("requirements", {})
        hint = "Complete the required interactions before continuing."
        if reqs.get("min_chat_responses"):
            needed = reqs["min_chat_responses"]
            current = session.chat_responses.get(target_step.get("step_id", ""), 0)
            hint = f"Answer at least {needed} question{'s' if needed > 1 else ''} ({current} so far)."
        elif reqs.get("min_exercise_answers"):
            needed = reqs["min_exercise_answers"]
            current = max(len(session.exercise_answers), len(session.sorting_answers))
            hint = f"Complete at least {needed} exercise{'s' if needed > 1 else ''} ({current} so far)."
        elif reqs.get("diagram_clicks"):
            remaining = [c for c in reqs["diagram_clicks"] if c not in session.diagram_clicks]
            hint = f"Click {len(remaining)} more element{'s' if len(remaining) > 1 else ''} in the diagram."
        elif reqs.get("reflection_submitted"):
            hint = "Submit your reflection before continuing."
        return {"completed": False, "reason": hint, "session": session.to_dict()}

    session.mark_step_complete(request.step_number)
    session.current_step = request.step_number + 1
    lesson_complete = len(session.completed_steps) >= len(steps)
    if lesson_complete:
        session.xp += SessionData.XP_AWARDS.get("lesson_complete", 0)
    save_session(session)
    return {"completed": True, "step_number": request.step_number, "lesson_complete": lesson_complete, "next_step": request.step_number + 1 if not lesson_complete else None, "session": session.to_dict()}

@app.get("/api/curriculum")
async def get_curriculum_overview():
    modules = {}
    for lid in sorted(LESSONS.keys()):
        meta = LESSONS[lid]["metadata"]
        module_name = meta.get("module", "Unknown Module")
        modules.setdefault(module_name, []).append({
            "lesson_id": lid, "title": meta["lesson_title"],
            "subtitle": meta.get("lesson_subtitle", ""),
            "position": meta.get("lesson_position", 0),
            "difficulty": meta.get("difficulty", "beginner"),
            "duration": meta.get("target_duration_minutes", 30),
            "prerequisites": meta.get("prerequisites", []),
            "objectives": meta.get("learning_objectives", []),
        })
    return {"modules": modules, "total_lessons": len(LESSONS)}

@app.get("/")
async def serve_frontend():
    index_path = FRONTEND_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return JSONResponse({"error": "Frontend not found"}, status_code=404)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")
