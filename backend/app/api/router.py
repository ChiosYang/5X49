from app.api import achievements, library_achievements, video_health
from app.api import graph
from fastapi import APIRouter
from app.api import identity_review, film_metadata, backups, exports

from app.api import analysis_review, ask, cinema_dna, core, events, explore, library, media, metadata, settings, system, workflows


api_router = APIRouter()
api_router.include_router(achievements.router)
api_router.include_router(library_achievements.router)
api_router.include_router(graph.router)
api_router.include_router(video_health.router)
api_router.include_router(backups.router)
api_router.include_router(exports.router)
api_router.include_router(film_metadata.router)
api_router.include_router(identity_review.router)
api_router.include_router(analysis_review.router)
api_router.include_router(ask.router)
api_router.include_router(cinema_dna.router)
api_router.include_router(core.router)
api_router.include_router(media.router)
api_router.include_router(workflows.router)
api_router.include_router(metadata.router)
api_router.include_router(events.router)
api_router.include_router(explore.router)
api_router.include_router(library.router)
api_router.include_router(settings.router)
api_router.include_router(system.router)
