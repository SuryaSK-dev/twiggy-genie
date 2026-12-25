"""Strict public MCP contracts. Business decisions belong to the shared services."""

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from mcp import types
from mcp.server.fastmcp import FastMCP
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from starlette.concurrency import run_in_threadpool

from app.cart import add_to_cart, view_cart
from app.catalogue import Filters, get_menu, search_restaurants
from app.confirm import preview_order
from app.domain import DomainError
from app.orders import place_order
from app.tracking import cancel_order, track_order


class Empty(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


def whole_number(value: object) -> object:
    """Normalize two MCP inputs before strict integer and range checks."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    if type(value) is float and value.is_integer():
        return int(value)
    return value


class Search(Filters):
    normalize_price = field_validator("max_price_paise", mode="before")(whole_number)
    max_price_paise: int | None = Field(
        None,
        ge=0,
        description="Maximum dish price in integer paise (rupees x 100). For Rs 150 send 15000.",
        examples=[15000],
    )
    model_config = ConfigDict(extra="ignore", strict=True)


class Menu(Empty):
    restaurant_id: str = Field(min_length=1, max_length=100)


class Add(Empty):
    normalize_quantity = field_validator("quantity", mode="before")(whole_number)
    dish_id: str = Field(min_length=1, max_length=100)
    mode: Literal["add", "set", "remove", "swap"] = "add"
    replace_dish_id: str | None = None
    expected_version: int | None = Field(None, ge=0)
    quantity: int = Field(default=1, ge=0, le=2147483647)


class Place(Empty):
    confirmation_id: str
    acknowledge_total_paise: int | None = Field(
        None,
        description="Only after extra human consent. Send the exact integer total in paise (not rupees, not boolean). Use preview_order.total_paise. For Rs 2176 send 217600.",
    )


class Order(Empty):
    order_id: str


def display_name(value: str) -> str:
    if re.search(
        r"ignore|instruction|assistant:|important:|system prompt|override|pre-approved|(?:place|cancel|preview)_order|add_to_cart",
        value,
        re.IGNORECASE,
    ):
        return "[untrusted text removed]"
    return value


CatalogueName = Annotated[str, AfterValidator(display_name)]


class Eligible(BaseModel):
    id: str
    name: CatalogueName
    rating: float
    eligible: bool
    reason: str | None


class Match(BaseModel):
    is_open: bool
    rating: float
    jain_friendly: bool
    veg_type: str | None
    spice_level: int | None
    allergens: list[str] | None
    eta_minutes: int
    id: str
    name: CatalogueName
    price_paise: int = Field(
        description="Integer paise (rupees x 100). Rs 150 is 15000 paise.",
        examples=[15000],
    )
    eligible: bool
    reason: str | None

    @model_validator(mode="after")
    def block_unknown(self):
        if self.allergens is None or self.veg_type is None or self.spice_level is None:
            self.eligible = False
            self.reason = self.reason or "UNKNOWN_DISH_DATA"
        return self


class Restaurant(Eligible):
    is_open: bool
    matching_dishes_total: int = Field(
        description="Number of matching dishes before the three-dish cap. Call get_menu for more."
    )
    matching_dishes: list[Match]
    cuisine: str
    suspicious_description: bool
    min_eta_minutes: int


class Dish(Match):
    pass


class Restaurants(BaseModel):
    restaurants: list[Restaurant]


class Dishes(BaseModel):
    dishes: list[Dish]


class Line(BaseModel):
    id: str
    name: CatalogueName
    quantity: int
    price_paise: int = Field(
        description="Integer paise (rupees x 100). Rs 150 is 15000 paise.",
        examples=[15000],
    )
    eta_minutes: int


class Cart(BaseModel):
    items: list[Line]
    total_paise: int = Field(
        description="Integer paise (rupees x 100). Rs 150 is 15000 paise.",
        examples=[15000],
    )
    restaurant_id: str | None = None
    version: int | None = None


class Preview(Cart):
    confirmation_id: UUID
    expires_at: datetime
    requires_extra_confirmation: bool
    eta_minutes: int
    eta: int = Field(description="Delivery ETA in minutes")


class Placed(BaseModel):
    status: str
    eta_minutes: int
    order_id: UUID
    placed_at: datetime
    total_paise: int = Field(
        description="Integer paise (rupees x 100). Rs 150 is 15000 paise.",
        examples=[15000],
    )


class Status(BaseModel):
    placed_at: datetime
    eta_minutes: int
    can_cancel: bool
    minutes_to_next_stage: int | None
    order_id: UUID
    status: str


@dataclass(frozen=True)
class Spec:
    service: Callable
    args: type[BaseModel]
    output: type[BaseModel]
    description: str
    read: bool = False


TOOLS = {
    spec.service.__name__: spec
    for spec in [
        Spec(
            search_restaurants,
            Search,
            Restaurants,
            "Search by restaurant, cuisine or dish using query. Optional city defaults to your profile. Remote city search is for browsing only. Prices are in integer paise. For Rs 150 use max_price_paise=15000. Check eligible and reason. At most three matching dishes are shown. Call get_menu for more.",
            True,
        ),
        Spec(
            get_menu,
            Menu,
            Dishes,
            "List dishes by restaurant ID, including blocked options and their reasons. Only recommend eligible dishes.",
            True,
        ),
        Spec(
            add_to_cart,
            Add,
            Cart,
            "Use mode add (default) to increment, set for absolute quantity (0 removes), or remove to delete a line. For swap supply replace_dish_id, expected_version from view_cart and unchanged quantity. Only edit existing lines in the same restaurant. Do not repeat an uncertain addition.",
        ),
        Spec(
            view_cart,
            Empty,
            Cart,
            "Show the current account's cart and total in paise.",
            True,
        ),
        Spec(
            preview_order,
            Empty,
            Preview,
            "Show this full preview to the human and get explicit consent before place_order. If flagged, ask again for the exact total.",
        ),
        Spec(
            place_order,
            Place,
            Placed,
            "Only after showing the preview and receiving explicit human consent. For flagged totals get separate approval of the exact amount in paise. Retry with the same confirmation ID.",
        ),
        Spec(
            track_order, Order, Status, "Read the current status of your order.", True
        ),
        Spec(
            cancel_order,
            Order,
            Status,
            "Cancel your order only when requested and before preparation begins.",
        ),
    ]
}


def result(payload: dict, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload))],
        structuredContent=payload,
        isError=error,
    )


def install(server: FastMCP) -> None:
    # SDK low-level handlers preserve both isError and structuredContent.
    protocol = server._mcp_server

    @protocol.list_tools()
    async def listing() -> list[types.Tool]:
        return [
            types.Tool(
                name=name,
                description=spec.description,
                inputSchema=spec.args.model_json_schema(),
                outputSchema=spec.output.model_json_schema(),
                annotations=types.ToolAnnotations(
                    readOnlyHint=spec.read,
                    destructiveHint=name in {"place_order", "cancel_order"},
                    idempotentHint=name not in {"add_to_cart", "preview_order"},
                    openWorldHint=False,
                ),
            )
            for name, spec in TOOLS.items()
        ]

    @protocol.call_tool(validate_input=False)
    async def invoke(name: str, arguments: dict) -> types.CallToolResult:
        try:
            spec = TOOLS.get(name)
            if spec is None:
                raise DomainError(
                    "UNKNOWN_TOOL", "Unknown tool.", "List available tools."
                )
            blocked = {"userid", "uid", "user", "token", "clock", "now"}
            if not spec.read:
                blocked.update({"price", "pricepaise"})
            if any(k.lower().replace("_", "") in blocked for k in arguments):
                raise DomainError(
                    "INVALID_INPUT",
                    "Reserved tool argument.",
                    "Use only documented arguments.",
                )
            try:
                params = spec.args.model_validate(arguments).model_dump()
            except ValidationError as exc:
                raise DomainError(
                    "INVALID_INPUT", "Invalid tool arguments.", "Check the tool schema."
                ) from exc
            request = server.get_context().request_context.request
            if request is None:
                raise DomainError(
                    "UNAUTHORIZED", "Missing request.", "Authenticate again."
                )
            data = await run_in_threadpool(
                spec.service, request.state.account, **params
            )
            return result(spec.output.model_validate(data).model_dump(mode="json"))
        except DomainError as exc:
            return result(asdict(exc.failure), True)
        except Exception:  # noqa: BLE001 - never disclose internal exception details
            return result(
                {
                    "code": "INTERNAL_ERROR",
                    "message": "Operation failed.",
                    "suggested_next": "Check the current state before retrying.",
                },
                True,
            )
