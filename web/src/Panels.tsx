import { useEffect, useState } from "react";
import {
  Clock3,
  Minus,
  Plus,
  ShoppingBag,
  Trash2,
  ArrowRight,
  ShieldCheck,
  Truck,
  Check,
  Timer,
} from "lucide-react";
import { money, type Cart, type Decision, type Quote, type Order } from "./api";

export function Basket({
  cart,
  busy,
  edit,
  review,
}: {
  cart: Cart;
  busy: boolean;
  edit: (id: string, qty: number) => void;
  review: () => void;
}) {
  return (
    <section className="panel">
      <h3>
        <ShoppingBag /> Your cart{" "}
        <span className="count">
          {cart.items.reduce((n, i) => n + i.quantity, 0)}
        </span>
      </h3>
      {cart.items.length === 0 ? (
        <div className="empty">
          <div className="stamp">
            <ShoppingBag />
            <span>✦</span>
          </div>
          <strong>Your cart is empty</strong>
          <p>
            Choose a dish from a menu or tell Genie what you’re craving.
          </p>
        </div>
      ) : (
        <>
          {cart.items.map((i) => (
            <div className="line" key={i.id}>
              <div className="spread">
                <div><strong>{i.name}</strong><small className="unit">{money(i.price_paise)} each · {i.eta_minutes} min</small></div>
                <b>{money(i.price_paise * i.quantity)}</b>
              </div>
              <div className="spread">
                <div className="qty">
                  <button
                    disabled={busy || i.quantity === 1}
                    aria-label={"Decrease " + i.name}
                    onClick={() => edit(i.id, i.quantity - 1)}
                  >
                    <Minus />
                  </button>
                  {i.quantity}
                  <button
                    disabled={busy}
                    aria-label={"Increase " + i.name}
                    onClick={() => edit(i.id, i.quantity + 1)}
                  >
                    <Plus />
                  </button>
                </div>
                <button
                  disabled={busy}
                  className="remove"
                  aria-label={"Remove " + i.name}
                  onClick={() => edit(i.id, 0)}
                >
                  <Trash2 size={17} />
                </button>
              </div>
            </div>
          ))}
          <div className="spread total">
            <b>Total</b>
            <b>{money(cart.total_paise)}</b>
          </div>
          <button className="primary" disabled={busy} onClick={review}>
            Review order <ArrowRight size={18} />
          </button>
        </>
      )}
    </section>
  );
}

export function Approval({
  quote,
  decision,
  act,
  busy,
}: {
  quote: Quote | null;
  decision: Decision;
  act: (choice: "approve" | "decline" | "cancel") => void;
  busy: boolean;
}) {
  const [now, setNow] = useState(Date.now);
  const [amount, setAmount] = useState("");
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(id);
  }, []);
  const secs = Math.max(
    0,
    Math.ceil((Date.parse(decision.expires_at) - now) / 1000),
  );
  const cancel = decision.state === "CANCEL_PENDING",
    high = decision.state === "HIGH_VALUE_AWAITING_AMOUNT";
  const exact =
    quote &&
    (amount.trim() === money(quote.total_paise).slice(1) ||
      amount.trim() === (quote.total_paise / 100).toFixed(2) ||
      amount.trim() === String(quote.total_paise / 100));
  return (
    <section className="confirm panel">
      <h3>
        {cancel
          ? "Cancel this order?"
          : high
            ? "Confirm the exact amount"
            : "Review your order"}
      </h3>
      {cancel ? (
        <p>
          Order · {decision.confirmation_id.slice(0, 8)}. This action cannot be
          undone.
        </p>
      ) : (
        quote && (
          <>
            {quote.items.map((i) => (
              <div key={i.id} className="spread">
                <span>
                  {i.quantity} × {i.name}
                </span>
                <b>{money(i.price_paise * i.quantity)}</b>
              </div>
            ))}
            <div className="spread total">
              <b>Total</b>
              <b>{money(quote.total_paise)}</b>
            </div>
            {quote.effective_budget_paise != null && (
              <p>Order limit · {money(quote.effective_budget_paise)}</p>
            )}
            <p>
              <Clock3 size={15} /> Estimated delivery in {quote.eta_minutes}{" "}
              minutes
            </p>
            {high ? (
              <label>
                Enter {money(quote.total_paise)} in rupees to confirm
                <input
                  autoFocus
                  inputMode="decimal"
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  placeholder="Exact total"
                  disabled={busy || !secs}
                />
              </label>
            ) : (
              quote.requires_extra_confirmation && (
                <p>Orders over ₹2,000 need a second confirmation.</p>
              )
            )}
          </>
        )
      )}
      <p>{high ? "Or send the exact rupee total in chat." : "You can also type yes or no in chat."}</p>
      <div className="timer">
        <Timer size={16} />
        {secs
          ? "Expires in " +
            Math.floor(secs / 60) +
            ":" +
            String(secs % 60).padStart(2, "0")
          : "Expired. Request a fresh review."}
      </div>
      <div className="actions">
        <button
          className="outline"
          disabled={busy || !secs}
          onClick={() => act("decline")}
        >
          {cancel ? "Keep order" : "Decline"}
        </button>
        <button
          className={cancel ? "primary danger" : "primary"}
          disabled={busy || !secs || (high && !exact)}
          onClick={() => act(cancel ? "cancel" : "approve")}
        >
          {cancel
            ? "Confirm cancellation"
            : high
              ? "Confirm " + money(quote!.total_paise)
              : "Confirm"}
        </button>
      </div>
    </section>
  );
}
export function Tracking({
  order,
  cancel,
  busy,
}: {
  order: Order;
  cancel: () => void;
  busy: boolean;
}) {
  const stages = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
  ];
  const index = stages.indexOf(order.status);
  return (
    <section className="panel">
      <h3>
        <Truck />
        Order tracking
      </h3>
      <p>Order · {order.order_id.slice(0, 8)}</p>
      {order.status === "CANCELLED" ? (
        <strong>Order cancelled</strong>
      ) : (
        <>
          <ol className="timeline" aria-label="Order progress">
            {stages.map((stage, n) => (
              <li
                key={stage}
                aria-current={n === index ? "step" : undefined}
                className={n === index ? "active" : n < index ? "passed" : ""}
              >
                {n < index ? <Check size={14} /> : <span />}
                {stage.replaceAll("_", " ").toLowerCase()}
                {n === index && <small>Current</small>}
              </li>
            ))}
          </ol>
          {index < 4 && (
            <p>
              Estimated arrival ·{" "}
              {new Date(
                Date.parse(order.placed_at) + order.eta_minutes * 60000,
              ).toLocaleTimeString("en-IN", {
                hour: "numeric",
                minute: "2-digit",
                timeZone: "Asia/Kolkata",
              })}{" "}
              IST
            </p>
          )}
          {order.can_cancel && (
            <button disabled={busy} className="outline remove" onClick={cancel}>
              Cancel order
            </button>
          )}
        </>
      )}
    </section>
  );
}
export function ProfileCard({
  address,
  diet,
  budget,
  allergens,
}: {
  address?: string | null;
  diet: string;
  budget: number;
  allergens: string[];
}) {
  return (
    <section className="panel safety">
      <h3>
        <ShieldCheck /> Your food profile
      </h3>
      {address && <p style={{ overflowWrap: "anywhere" }}>Deliver to {address}</p>}
      <div className="spread">
        <span>Diet</span>
        <b>
          {
            {
              veg: "Vegetarian",
              nonveg: "Non-vegetarian",
              jain: "Jain",
              eggetarian: "Eggetarian",
            }[diet]
          }
        </b>
      </div>
      <div className="spread">
        <span>Order budget</span>
        <b>{money(budget)}</b>
      </div>
      <div className="spread">
        <span>Allergens</span>
        <b>
          {allergens.map((a) => a.replace("_", " ")).join(", ") ||
            "None listed"}
        </b>
      </div>
    </section>
  );
}
