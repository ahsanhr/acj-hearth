from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from app.api.deps import get_database

router = APIRouter()


@router.get("/live")
async def liveness(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"status": "live"}


@router.get("/ready")
async def readiness(response: Response, database=Depends(get_database)):
    response.headers["Cache-Control"] = "no-store"
    try:
        await database.command("ping")
    except PyMongoError:
        return JSONResponse(
            {"detail": "Database unavailable."},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    return {"status": "ready"}
