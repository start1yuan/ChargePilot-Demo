from backend.app.knowledge.cache import SessionCache
from backend.app.knowledge.context import ContextBuilder
from backend.app.knowledge.memory import MemoryService
from backend.app.knowledge.rag import Knowledge
from backend.app.knowledge.vectors import Vectors


def attach(state):
    state.vectors = Vectors(state.engine, state.settings)
    state.session_cache = SessionCache(state.settings)
    state.memory = MemoryService(state.engine, state.vectors, state.session_cache)
    state.knowledge = Knowledge(state.engine, state.vectors, state.settings)
    state.context_builder = ContextBuilder(
        state.engine, state.settings, state.memory, state.knowledge, state.session_cache
    )


async def close(state):
    await state.knowledge.close()
    await state.vectors.close()
    await state.session_cache.close()
