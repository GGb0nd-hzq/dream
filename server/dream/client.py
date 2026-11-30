
from __future__ import annotations

from .auth import AuthClient
from .classroom import ClassroomClient, LessonChannel, LessonTokenCache
from .config import ClientConfig
from .courses import CourseClient
from .http import AsyncTransport
from .models import Session
from .problem_image import ProblemImageService
from .quiz import DraftStore, QuizClient
from .quiz_study import QuizStudyClient

class RainClassroom:

    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        token_cache: LessonTokenCache | None = None,
    ) -> None:
        self.config = config or ClientConfig()
        self.transport = AsyncTransport(self.config)
        self.auth = AuthClient(self.transport, self.config)
        self.courses = CourseClient(self.transport, self.config)
        self.classroom = ClassroomClient(self.transport, self.config, token_cache=token_cache)
        self.quiz = QuizClient(self.transport, self.config, classroom=self.classroom)
        self.study = QuizStudyClient(self.transport, self.config, courses=self.courses)
        self.problem_image = ProblemImageService(self.transport)

    async def aclose(self) -> None:
        await self.transport.aclose()

    async def __aenter__(self) -> "RainClassroom":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def quick_enter(self, session: Session, lesson_id: str):
        return await self.classroom.enter_lesson(session, lesson_id)

    def channel(self, session: Session, tokens, on_event=None) -> LessonChannel:
        return LessonChannel(session, tokens, self.config, on_event=on_event)

    def draft_store(self, root: str = "drafts") -> DraftStore:
        return DraftStore(root)
