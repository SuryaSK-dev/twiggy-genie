import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import {
  Sparkles,
  Clock3,
  Mic,
  Square,
  Volume2,
  VolumeX,
  MapPin,
  LogOut,
  SendHorizontal,
  Star,
  Store,
  ChevronRight,
  ShoppingBag,
  Heart,
  Trash2,
  X,
  Utensils,
  Truck,
  Leaf,
  Activity,
  Check,
} from "lucide-react";
import {
  api,
  errorText,
  fail,
  money,
  type Cart,
  type Quote,
  type Decision,
  type Restrictions,
  type Profile,
  type Preference,
  type Order,
  type Option,
  type Failure,
  type Result,
} from "./api";
import { useVoice } from "./useVoice";
import { Brand, Genie } from "./Art";
import { Approval, Basket, ProfileCard, Tracking } from "./Panels";

type Post = {
  kind: "me" | "bot" | "tool" | "error" | "options";
  text: string;
  options?: Option[];
};
const empty: Cart = { items: [], total_paise: 0 };

function replyText(text: string) {
  return text.split(/\*\*([^*\n]+)\*\*/g).map((part, index) =>
    index % 2 ? <strong key={index}>{part}</strong> : part,
  );
}

function Options({
  items,
  send,
  busy,
}: {
  items: (Option & {
    rating?: number;
    veg_type?: string | null;
    spice_level?: number | null;
  })[];
  send: (message: string, label: string) => void;
  busy: boolean;
}) {
  const [limit, more] = useState(4);
  const sorted = [...items].sort(
    (a, b) => Number(b.eligible) - Number(a.eligible),
  );
  return (
    <div className="options">
      <b className="kicker">{items[0]?.price_paise == null ? "Restaurants" : "Menu"} · {items.length}</b>
      {sorted.slice(0, limit).map((item) => {
        const dish = item.price_paise != null;
        const eta = item.eta_minutes ?? item.min_eta_minutes;
        const action = dish ? "Add" : "View menu";
        return (
          <article className="choice" key={item.id}>
            <div className="details">
              <div className="facts">
                {dish ? item.veg_type && (
                  <span className={"diet " + item.veg_type}>
                    {item.veg_type === "nonveg" ? "Non-veg" : item.veg_type}
                  </span>
                ) : <Store size={16} />}
                {item.rating != null && <span><Star size={13} fill="currentColor" />{item.rating}</span>}
                {eta != null && <span><Clock3 size={14} />{eta} min</span>}
              </div>
              <strong>{item.name}</strong>
              {item.cuisine && <small>{item.cuisine}</small>}
              {item.spice_level != null && <small>Spice level {item.spice_level}</small>}
              {!!item.allergens?.length && <small>Contains {item.allergens.join(", ").replaceAll("_", " ")}</small>}
              {!item.eligible && <small className="reason">{item.reason?.replaceAll("_", " ").toLowerCase() || "Unavailable"}</small>}
            </div>
            <div className="pick">
              {item.price_paise != null && <b>{money(item.price_paise)}</b>}
              <button
                aria-label={action + " " + item.name}
                disabled={!item.eligible || busy}
                onClick={() => send((dish ? "add " : "menu ") + item.id,
                  (dish ? "Add " : "Show menu · ") + item.name)}
              >
                {dish ? "Add +" : <>Menu <ChevronRight /></>}
              </button>
            </div>
          </article>
        );
      })}
      {limit < items.length && (
        <button
          className="text"
          disabled={busy}
          onClick={() => more(limit + 6)}
        >
          Show more ({items.length - limit})
        </button>
      )}
    </div>
  );
}
function mealSuggestion() {
  const hour = Number(
    new Intl.DateTimeFormat("en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      hourCycle: "h23",
    }).format(new Date()),
  );
  const meal =
    hour < 5 || hour >= 23 ? "late-night snacks" :
    hour < 11 ? "breakfast" :
    hour < 16 ? "lunch" :
    hour < 19 ? "evening snacks" : "dinner";
  return `Show me suggestions for ${meal}`;
}

export default function Workspace({
  token,
  leave,
}: {
  token: string;
  leave: () => void;
}) {
  const client = useMemo(() => api(token, leave), [token, leave]);
  const [profile, setProfile] = useState<Profile>();
  const [limits, setLimits] = useState<Restrictions>();
  const [fake, setFake] = useState(false);
  const [posts, update] = useState<Post[]>([]);
  const [draft, type] = useState("");
  const [busy, wait] = useState(false);
  const [error, warn] = useState("");
  const voice = useVoice(
    (text) => type((old) => [old.trim(), text].filter(Boolean).join(" ").slice(0, 1200)),
    warn,
  );
  const [pulse, beat] = useState(0);
  const [cart, setCart] = useState<Cart>(empty);
  const [quote, setQuote] = useState<Quote | null>(null);
  const [pending, decide] = useState<Decision | null>(null);
  const [prefs, save] = useState<Preference[]>([]);
  const [order, setOrder] = useState<Order>();
  const [orderId, select] = useState(
    () => sessionStorage.getItem("twiggyOrder") || "",
  );
  const [pollError, report] = useState("");
  const [tab, show] = useState<"chat" | "cart">("chat");
  const dialog = useRef<HTMLDialogElement>(null);
  const feed = useRef<HTMLDivElement>(null);
  const side = useRef<HTMLElement>(null);
  const locked = useRef(false);
  const lastStatus = useRef("");
  const refreshPrefs = useCallback(
    () => client.json<Preference[]>("/api/genie/preferences").then(save),
    [client],
  );
  const refreshCart = useCallback(async () => {
    const data = await client.read<Cart>("view_cart");
    setCart(data);
    return data;
  }, [client]);
  function reset() {
    decide(null);
    setQuote(null);
  }
  function post(kind: Post["kind"], text: string, options?: Option[]) {
    update((old) => [...old, { kind, text, options }]);
    if (kind === "bot") voice.read(text);
  }
  function watch(id: string) {
    if (!/^[a-f0-9-]{36}$/i.test(id)) return;
    sessionStorage.setItem("twiggyOrder", id);
    select(id);
    if (id !== orderId) setOrder(undefined);
    show("cart");
  }
  useEffect(() => {
    let stopped = false;
    async function initialize() {
      const [p, state, basket] = await Promise.all([
        client.json<Profile>("/api/profile"),
        client.json<Decision>("/api/genie/state"),
        client.read<Cart>("view_cart"),
      ]);
      if (stopped) return;
      setProfile(p);
      setFake(Boolean(state.fake));
      setLimits(state.temporary_restrictions);
      setCart(basket);
      if (state.state === "CANCEL_PENDING") decide(state);
      if (
        state.confirmation_id &&
        state.state !== "CANCEL_PENDING" &&
        basket.items.length
      )
        warn(
          "A previous review is pending. Review your cart again before confirming.",
        );
      await refreshPrefs();
    }
    initialize().catch((e) => {
      if (!stopped) warn(errorText(e));
    });
    return () => {
      stopped = true;
    };
  }, [client, refreshPrefs]);
  useEffect(() => {
    if (!orderId) return;
    const controller = new AbortController();
    let cursor = "", stage = "", timer: number;
    async function listen() {
      try {
        await client.track(orderId, controller.signal, cursor, (data, next) => {
          if (controller.signal.aborted) return;
          cursor = next;
          report("");
          setOrder(data);
          stage = data.status;
          const key = orderId + ":" + stage;
          if (key !== lastStatus.current) {
            lastStatus.current = key;
            const text = "Order " + orderId.slice(0, 8) + " · " + stage.toLowerCase().replaceAll("_", " ");
            update(old => [...old, {kind: "bot", text}]);
          }
        });
      } catch (e) {
        if (!controller.signal.aborted) report(errorText(e));
      }
      if (!controller.signal.aborted && !["CANCELLED", "DELIVERED"].includes(stage))
        timer = window.setTimeout(listen, 5000);
    }
    void listen();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [orderId, client]);
  useEffect(() => {
    const pane = feed.current;
    if (!pane) return;
    pane.scrollTop = posts.length ? pane.scrollHeight : 0;
    // Start long menus at their first item, including after the short closing reply.
    const results = pane.querySelector(".options:last-child, .options:nth-last-child(2):has(+ .bot)");
    if (results && results.clientHeight > pane.clientHeight) {
      pane.scrollTop += results.getBoundingClientRect().top - pane.getBoundingClientRect().top - 14;
    }
  }, [posts, tab]);
  useEffect(() => {
    if (side.current) side.current.scrollTop = 0;
  }, [pending, orderId, tab]);
  async function run(work: () => Promise<void>) {
    if (locked.current) return;
    voice.stop();
    locked.current = true;
    wait(true);
    warn("");
    beat(0);
    try {
      await work();
    } catch (e) {
      warn(errorText(e));
    } finally {
      try {
        const state = await client.json<Decision>("/api/genie/state");
        setLimits(state.temporary_restrictions);
      } catch {
        warn((current) => current || "Could not refresh restrictions. Reload to check them.");
      }
      locked.current = false;
      wait(false);
    }
  }
  async function signOut() {
    if (locked.current) return;
    locked.current = true;
    wait(true);
    voice.stop();
    try {
      await client.json<void>("/api/auth/logout", "POST");
      leave();
    } catch {
      warn("Sign-out could not be confirmed. Please retry.");
      locked.current = false;
      wait(false);
    }
  }
  function send(message: string, label = message) {
    if (!message.trim() || locked.current) return;
    void run(async () => {
      type("");
      post("me", label.replaceAll(token, "[redacted]"));
      show("chat");
      let closed=false;
      let preview: Quote | null = null;
      let reply = "";
      let bubble: Post | undefined;
      function finishReply() {
        if (bubble) voice.read(reply);
        reply = "";
        bubble = undefined;
      }
      await client.chat(message.trim(), (kind, data) => {
        if (kind !== "token" && kind !== "heartbeat") finishReply();
        switch (kind) {
          case "token": {
            reply += (data as { text: string }).text;
            if (!reply.trim()) break;
            const previous = bubble;
            const next: Post = { kind: "bot", text: reply };
            bubble = next;
            update((old) => previous
              ? old.map((item) => item === previous ? next : item)
              : [...old, next]);
            break;
          }
          case "heartbeat":
            beat((n) => n + 1);
            break;
          case "tool_call":
            post("tool", (data as Result).name.replaceAll("_", " "));
            break;
          case "tool_result": {
            const result = (data as Result).data;
            if (result.error) post("error", fail(result.error));
            const items = result.restaurants ?? result.dishes;
            if (items?.length)
              post("options", result.dishes ? "Menu" : "Restaurants", items);
            if (result.items) setCart(result as Cart);
            break;
          }
          case "cart_update": {
            reset();
            const next = data as Cart;
            setCart(next);
            post("bot", "Cart updated · " + money(next.total_paise));
            break;
          }
          case "review_closed":
            closed=true;
            reset();
            break;
          case "preview":
            reset();
            preview = data as Quote;
            break;
          case "awaiting_consent": {
            const state = data as Decision;
            if (state.state === "CANCEL_PENDING") {
              setQuote(null);
              decide(state);
            } else if (state.state==="HIGH_VALUE_AWAITING_AMOUNT" && quote && quote.confirmation_id===state.confirmation_id && quote.total_paise===state.total_paise) {
              decide(state);
            } else if (
              state.state === "AWAITING_CONSENT" &&
              preview &&
              preview.confirmation_id === state.confirmation_id &&
              state.total_paise === preview.total_paise
            ) {
              setQuote(preview);
              decide(state);
            } else {
              reset();
              warn("Review changed. Please request a new preview.");
              break;
            }
            show("cart");
            break;
          }
          case "order_update": {
            const status = data as Order;
            // A completed review already has a human-readable reply.
            lastStatus.current = status.order_id + ":" + status.status;
            if (!closed) {
              post("bot", "Order status · " + status.status.replaceAll("_", " ").toLowerCase());
            }
            if (status.order_id !== "[redacted]") watch(status.order_id);
            break;
          }
          case "error":
            post("error", fail(data as Failure));
            break;
        }
      },pending?.confirmation_id ?? null);
      finishReply();
      if(closed) await refreshCart();
      await refreshPrefs();
    });
  }

  function edit(id: string, quantity: number) {
    void run(async () => {
      const path = "/api/cart/items/" + encodeURIComponent(id);
      const next = await client.json<Cart>(
        path,
        quantity ? "PATCH" : "DELETE",
        quantity ? { quantity } : undefined,
      );
      setCart(next);
      if (quote) reset();
    });
  }
  function act(choice: "approve" | "decline" | "cancel") {
    if (!pending || Date.parse(pending.expires_at) <= Date.now()) return;
    void run(async () => {
      const high = pending.state === "HIGH_VALUE_AWAITING_AMOUNT";
      const extra =
        choice === "approve" && high && quote
          ? { acknowledge_total_paise: quote.total_paise }
          : {};
      const state = await client.json<Decision>("/api/genie/consent", "POST", {
        confirmation_id: pending.confirmation_id,
        decision: choice,
        ...extra,
      });
      if (state.state === "HIGH_VALUE_AWAITING_AMOUNT") {
        if (
          !quote ||
          state.total_paise !== quote.total_paise ||
          state.confirmation_id !== quote.confirmation_id
        ) {
          reset();
          throw new Error("Total changed. Review again.");
        }
        decide(state);
        return;
      }
      reset();
      if (state.state === "PLACED" && state.order_id) {
        lastStatus.current = state.order_id + ":PLACED";
        post("bot", "Order placed! Follow its progress in Order tracking.");
        setCart(empty);
        watch(state.order_id);
        await refreshCart();
      } else if (state.status === "CANCELLED") {
        lastStatus.current = pending.confirmation_id + ":CANCELLED";
        post("bot", "Order cancelled.");
        setOrder((current) =>
          current
            ? { ...current, status: "CANCELLED", can_cancel: false }
            : undefined,
        );
      } else if (choice === "decline")
        post(
          "bot",
          pending.state === "CANCEL_PENDING"
            ? "Your order is still active."
            : "Review declined. Your cart is unchanged.",
        );
    });
  }
  useEffect(() => {
    if (!pending) return;
    const timer = window.setTimeout(
      () => {
        decide(null);
        setQuote(null);
        warn(
          pending.state === "CANCEL_PENDING"
            ? "Cancellation expired. Request cancellation again."
            : "Preview expired. Review the cart again.",
        );
      },
      Math.max(0, Date.parse(pending.expires_at) - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [pending]);
  const disabled = busy || !profile;
  const [meal, setMeal] = useState(mealSuggestion);
  useEffect(() => {
    const timer = setInterval(() => setMeal(mealSuggestion()), 60_000);
    return () => clearInterval(timer);
  }, []);
  const suggestions = [
    { icon: Clock3, text: meal },
    { icon: Utensils, text: "Browse restaurants" },
    { icon: Leaf, text: "Find a vegetarian meal" },
    { icon: Sparkles, text: "Something spicy" },
    { icon: Truck, text: "Track my order" },
    { icon: Heart, text: "Order my usual" },
  ];
  return (
    <main className="workspace" data-tab={tab}>
      <header>
        <div className="wrap">
          <Brand />
          <span className="location">
            <MapPin size={16} />
            {profile?.city || "Connecting"}
          </span>
          <div className="nav">
            <button
              aria-label="Saved preferences"
              onClick={() => dialog.current?.showModal()}
            >
              <Heart />
              <span>Preferences</span>
            </button>
            <button disabled={busy} aria-label="Sign out" onClick={signOut}>
              <LogOut />
              <span>Sign out</span>
            </button>
          </div>
        </div>
      </header>
      <div className="tabs">
        <button
          className={tab === "chat" ? "chosen" : ""}
          onClick={() => show("chat")}
        >
          <Sparkles /> Chat
        </button>
        <button
          className={tab === "cart" ? "chosen" : ""}
          onClick={() => show("cart")}
        >
          <ShoppingBag />
          Cart & orders ({cart.items.length})
        </button>
      </div>
      {error && (
        <div role="alert" className="wrap banner">
          {error}
          <button onClick={() => warn("")} aria-label="Dismiss">
            <X />
          </button>
        </div>
      )}
      <div className="wrap grid">
        <section className="conversation">
          <div className="feed" ref={feed}>
            {posts.length === 0 ? (
              <div className="welcome">
                <div className="welcome-banner">
                  <Genie />
                  <div>
                    <span className="kicker">Twiggy Genie{profile && " · " + profile.city}</span>
                    <h1>What are you <i>craving?</i></h1>
                    <p>Tell me your tastes and budget. I’ll check your food profile as we go.</p>
                  </div>
                </div>
                <h3>Quick picks</h3>
                <div className="quick">
                  {suggestions.map(({ icon: Icon, text }) => (
                    <button
                      disabled={disabled}
                      key={text}
                      onClick={() => send(text)}
                    >
                      <Icon />
                      {text}
                      <ChevronRight />
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="posts" role="log" aria-label="Conversation">
                {posts.map((m, i) =>
                  m.kind === "options" ? (
                    <Options
                      key={i}
                      items={m.options!}
                      send={send}
                      busy={disabled}
                    />
                  ) : (
                    <div key={i} className={"post " + m.kind}>
                      {m.kind === "tool" && <Activity size={15} />}
                      {m.kind === "bot" && <Sparkles size={17} />}
                      <span>{m.kind === "bot" ? replyText(m.text) : m.text}</span>
                    </div>
                  ),
                )}
              </div>
            )}
          </div>
          <div className="composer">
            {limits && (limits.diet || limits.allergens.length > 0) && (
              <div className="restrictions" role="status">
                <strong>Temporary restrictions</strong>
                {limits.diet && <span> · Diet: {limits.diet}</span>}
                {limits.allergens.length > 0 && (
                  <span> · Avoid: {limits.allergens.join(", ").replaceAll("_", " ")}</span>
                )}
                <div>Send <code>reset temporary restrictions</code> to clear. Profile rules stay.</div>
              </div>
            )}
            <div className="activity" role="status">
              {busy ? (
                <>
                  <span className="dot" /> Genie is working…{" "}
                  {pulse > 0 ? "· Heartbeat " + pulse : ""}
                </>
              ) : pending ? (pending.state==="HIGH_VALUE_AWAITING_AMOUNT" ? "Enter the exact rupee total or type no." : "Type yes to confirm or no to decline.") : fake ? (
                "Demo model · Browse menus, add items, then review your cart."
              ) : (
                "Genie · Confirm every order before placement."
              )}
            </div>
            {voice.canSpeak && (
              <button type="button" className="read-aloud" aria-pressed={voice.aloud}
                onClick={voice.toggle}>
                {voice.aloud ? <Volume2 /> : <VolumeX />}
                Read replies aloud · {voice.aloud ? "On" : "Off"}
              </button>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (!voice.listening) send(draft);
              }}
            >
              <input
                readOnly={voice.listening}
                maxLength={1200}
                value={draft}
                onChange={(e) => type(e.target.value)}
                aria-label="Message Genie"
                placeholder={voice.listening ? "Listening… Review before sending." : "Ask Genie about food or your order…"}
              />
              {voice.canDictate && (
                <button type="button" className="mic"
                  aria-label={voice.listening ? "Stop dictation" : "Dictate message"}
                  aria-pressed={voice.listening}
                  title="Dictate in English (India), then press Send"
                  disabled={disabled}
                  onClick={voice.dictate}>
                  {voice.listening ? <Square /> : <Mic />}
                </button>
              )}
              <button
                disabled={disabled || voice.listening || !draft.trim()}
                aria-label="Send message"
              >
                <SendHorizontal />
              </button>
            </form>
          </div>
        </section>
        <aside ref={side}>
          {pending && (
            <Approval
              key={pending.confirmation_id}
              decision={pending}
              quote={quote}
              act={act}
              busy={busy}
            />
          )}
          {pollError && <div role="alert">{pollError}</div>}
          {order && (
            <Tracking
              order={order}
              busy={
                busy ||
                !!(pending && Date.parse(pending.expires_at) > Date.now())
              }
              cancel={() => send("cancel " + order.order_id, "Cancel my order")}
            />
          )}
          <Basket
            cart={cart}
            busy={disabled}
            edit={edit}
            review={() => send("checkout", "Review my order")}
          />
          {profile && (
            <ProfileCard
              address={profile.address}
              diet={profile.diet}
              allergens={profile.allergens}
              budget={profile.budget_paise}
            />
          )}
          {profile?.warning && <div role="alert">{profile.warning}</div>}
        </aside>
      </div>
      <dialog ref={dialog}>
        <h3>
          <Heart /> Saved preferences
          <button aria-label="Close" onClick={() => dialog.current?.close()}>
            <X />
          </button>
        </h3>
        <p>
          Tell Genie “I prefer spicy” or “I prefer South Indian” to save a
          preference.
        </p>
        {prefs.length === 0 ? (
          <p>No saved preferences yet.</p>
        ) : (
          prefs.map((p) => (
            <div className="spread line" key={p.id}>
              <span>
                <Check size={16} /> {p.preference}
              </span>
              <button
                className="remove"
                disabled={busy}
                aria-label={"Delete " + p.preference}
                onClick={() =>
                  void run(async () => {
                    await client.json(
                      "/api/genie/preferences/" + encodeURIComponent(p.id),
                      "DELETE",
                    );
                    await refreshPrefs();
                  })
                }
              >
                <Trash2 />
              </button>
            </div>
          ))
        )}
        {error && <div role="alert">{error}</div>}
      </dialog>
    </main>
  );
}
