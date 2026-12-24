import asyncio
import json
from dataclasses import asdict
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.auth import identity
from app.db import connect
from app.domain import DomainError
from app.genie import checkout, llm
from app.genie.agent import clean, mcp_calls, turn
from app.genie.memory import recall
from app.genie.preferences import remember
from app.genie.preferences import router as preferences_router
from app.tracking import track_order

router = APIRouter(prefix="/api/genie")
Account = Annotated[UUID, Depends(identity)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Message(Body):
    review_id: UUID | None = None
    message: str = Field(min_length=1, max_length=1200)


class Decision(Body):
    confirmation_id: UUID
    decision: Literal["approve", "decline", "cancel"]
    acknowledge_total_paise: StrictInt | None = None


def unwrap(error: Exception) -> DomainError:
    if isinstance(error, ExceptionGroup):
        return unwrap(error.exceptions[0])
    if isinstance(error, DomainError):
        return error
    if isinstance(error, llm.Limited):
        return DomainError("RATE_LIMIT", "Too many requests.", "Wait one minute.")
    return DomainError(
        "UNAVAILABLE", "Genie unavailable.", "Check state before retrying."
    )


TRACK_INTERVAL = 5


@router.get("/orders/{order_id}/events")
async def order_events(uid: Account, order_id: UUID, request: Request):
    first = await run_in_threadpool(track_order, uid, order_id)

    async def stream():
        last = request.headers.get("last-event-id")
        order = first
        while True:
            cursor = f"{order_id}:{order['status']}:{order['minutes_to_next_stage']}"
            if cursor != last:
                yield f"id: {cursor}\nevent: order_update\ndata: {json.dumps(jsonable_encoder(order))}\n\n"
                last = cursor
            else:
                yield ": heartbeat\n\n"
            if order["status"] in {"CANCELLED", "DELIVERED"}:
                return
            await asyncio.sleep(TRACK_INTERVAL)
            order = await run_in_threadpool(track_order, uid, order_id)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/state")
async def current(uid: Account):
    return {**await checkout.read(uid), "fake": isinstance(llm.model(), llm.FakeLLM)}


@router.post("/consent")
async def decide(uid: Account, body: Decision, request: Request):
    credential = request.headers["authorization"].split()[1]
    try:
        return await checkout.consent(
            uid,
            credential,
            body.confirmation_id,
            body.decision,
            body.acknowledge_total_paise,
        )
    except Exception as exc:  # noqa: BLE001 - sanitize transport failures
        raise unwrap(exc) from None


def record(uid: UUID, tokens: int) -> None:
    with connect() as c, c.begin():
        c.execute(
            text("""INSERT INTO genie_sessions(user_id,state,tokens) VALUES(:u,'BROWSING',:t)
        ON CONFLICT(user_id) DO UPDATE SET tokens=genie_sessions.tokens+excluded.tokens"""),
            {"u": uid, "t": tokens},
        )


@router.post("/chat")
async def chat(uid: Account, body: Message, request: Request):
    credential = request.headers["authorization"].split()[1]
    model = llm.model()
    queue: asyncio.Queue = asyncio.Queue()

    async def produce():
        mcp_calls.set(0)
        llm.diagnostic.set(None)
        llm.step_name.set("start_chat")
        try:
            decision = await checkout.typed_reply(
                uid,
                credential,
                body.message,
                body.review_id if "review_id" in body.model_fields_set else ...,
            )
            if decision is not None:
                state = decision.get("state")
                if body.message.strip().casefold() == "no":
                    recent = recall(uid)
                    if recent and recent[-1].pop("offer", None):
                        state = "DECLINED"
                if state == "HIGH_VALUE_AWAITING_AMOUNT":
                    total = decision["total_paise"]
                    reply = f"Please type the exact total of Rs {total // 100}.{total % 100:02d} to confirm."
                    await queue.put(("awaiting_consent", decision))
                elif state == "NEED_DECISION":
                    reply = "Please review the pending action and reply yes or no."
                else:
                    await queue.put(("review_closed", {}))
                    if state == "PLACED" or decision.get("status") == "CANCELLED":
                        reply = (
                            "Order placed." if state == "PLACED" else "Order cancelled."
                        )
                        await queue.put(
                            (
                                "order_update",
                                {
                                    "order_id": decision["order_id"],
                                    "status": decision.get("status", "PLACED"),
                                },
                            )
                        )
                    else:
                        reply = (
                            "Declined. Nothing was changed."
                            if state == "DECLINED"
                            else "No matching active review. Please request a fresh review."
                        )
                await queue.put(("token", {"text": reply}))
                return
            if isinstance(model, llm.Providers):
                model.require_key()
            prefs = await run_in_threadpool(remember, uid, body.message)
            message = body.message.replace(credential, "[redacted]")
            async for kind, data in turn(
                uid, credential, message, model, checkout.request, prefs
            ):
                if kind == "usage":
                    await run_in_threadpool(record, uid, data["tokens"])
                else:
                    if kind == "outcome" and data.get("action") in {
                        "refuse_with_alternative",
                        "usual_offer",
                    }:
                        await checkout.read(uid, "reset")
                        await queue.put(("review_closed", {}))
                    if kind == "preview":
                        data["items"] = clean(data["items"], credential)
                    if kind == "token":
                        for part in data["text"].splitlines(keepends=True):
                            await queue.put((kind, {**data, "text": part}))
                    else:
                        await queue.put((kind, data))
                    if kind == "tool_result" and data["name"] == "track_order":
                        await queue.put(("order_update", data["data"]))
        except Exception as exc:  # noqa: BLE001 - map transport failures without diagnostics
            llm.record_failure(exc)
            await queue.put(("error", asdict(unwrap(exc).failure)))
        finally:
            meta = (
                {"attempts": clean(model.attempts, credential)}
                if isinstance(model, llm.Providers)
                else {}
            )
            if llm.diagnostic.get():
                meta["diagnostic"] = llm.diagnostic.get()
            meta["mcp_calls"] = mcp_calls.get()
            await queue.put(("done", meta))

    async def stream():
        task = asyncio.create_task(produce())
        try:
            while True:
                try:
                    kind, data = await asyncio.wait_for(queue.get(), 10)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                yield f"event: {kind}\ndata: {json.dumps(jsonable_encoder(data))}\n\n"
                if kind == "done":
                    return
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


router.include_router(preferences_router)
