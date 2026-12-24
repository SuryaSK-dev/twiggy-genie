import { useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowRight,
  Eye,
  EyeOff,
  Mail,
  MapPin,
  LockKeyhole,
  Sparkles,
} from "lucide-react";
import "@fontsource-variable/dm-sans/wght.css";
import "@fontsource-variable/fraunces/wght.css";
import "@fontsource-variable/fraunces/wght-italic.css";
import { api, errorText } from "./api";
import { Brand, Genie } from "./Art";
import Workspace from "./Workspace";
import "./style.css";

function SignIn({ enter }: { enter: (token: string) => void }) {
  const [mode, setMode] = useState<"login" | "signup" | "demo">("login");
  const [show, reveal] = useState(false);
  const [busy, wait] = useState(false);
  const [error, warn] = useState("");
  const login = mode === "login",
    demo = mode === "demo";
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = new FormData(e.currentTarget);
    const profile = {
      city: form.get("city"),
      ...(mode==="signup" ? {address:String(form.get("address")).trim()} : {}),
      diet: form.get("diet"),
      budget: Number(form.get("budget")),
      allergens: form.getAll("allergens"),
    };
    const credentials = {
      email: String(form.get("email")).trim(),
      password: form.get("password"),
    };
    wait(true);
    warn("");
    try {
      const data = await api("", () => {}).json<{ token: string }>(
        demo ? "/api/eval/token" : "/api/auth/" + mode,
        "POST",
        demo ? profile : login ? credentials : { ...credentials, profile },
      );
      enter(data.token);
    } catch (e) {
      warn(errorText(e));
    } finally {
      wait(false);
    }
  }
  function change(next: typeof mode) {
    setMode(next);
    warn("");
    reveal(false);
  }
  return (
    <main className="signin">
      <section className="hero">
        <Brand />
        <div className="pitch">
          <Genie />
          <h1>
            Your wish,
            <br />
            <i>served fresh.</i>
          </h1>
          <p>
            Tell Genie what you’re craving. Find a meal that fits your taste,
            diet and budget.
          </p>
        </div>
        <div className="dots">✦ ✦ ✦</div>
      </section>
      <section className="access">
        <form onSubmit={submit} key={mode}>
          <div className="eyebrow">
            <Sparkles size={16} />{" "}
            {login ? "SIGN IN" : demo ? "TRY GENIE" : "GET STARTED"}
          </div>
          <h2>
            {login
              ? "Welcome back"
              : demo
                ? "Your demo profile"
                : "Create an account"}
          </h2>
          <p>
            {login
              ? "Sign in to start your next order."
              : demo
                ? "Explore with a fresh test account. Orders are simulated."
                : "Set your preferences for safer recommendations."}
          </p>
          <fieldset disabled={busy}>
            {!demo && (
              <>
                <label>
                  Email address
                  <div className="field">
                    <Mail />
                    <input
                      required
                      type="email"
                      name="email"
                      autoComplete="email"
                      maxLength={254}
                      placeholder="you@example.com"
                    />
                  </div>
                </label>
                <label>
                  Password
                  <div className="field">
                    <LockKeyhole />
                    <input
                      required
                      name="password"
                      minLength={8}
                      maxLength={256}
                      type={show ? "text" : "password"}
                      autoComplete={login ? "current-password" : "new-password"}
                      placeholder={
                        login ? "Enter your password" : "At least 8 characters"
                      }
                    />
                    <button
                      type="button"
                      aria-label={show ? "Hide password" : "Show password"}
                      onClick={() => reveal(!show)}
                    >
                      {show ? <EyeOff /> : <Eye />}
                    </button>
                  </div>
                </label>
              </>
            )}
            {!login && (
              <>
                {!demo && (
                  <label>Delivery address
                    <div className="field">
                      <MapPin />
                      <input required name="address" autoComplete="street-address" maxLength={500} pattern=".*\S.*" placeholder="House, street and locality" />
                    </div>
                  </label>
                )}
                <div className="duo">
                  <label>
                    City
                    <select name="city">
                      {[
                        "Bengaluru",
                        "Mumbai",
                        "Hyderabad",
                        "Chennai",
                        "Delhi",
                        "Pune",
                      ].map((c) => (
                        <option key={c}>{c}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Diet
                    <select name="diet">
                      <option value="veg">Vegetarian</option>
                      <option value="nonveg">Non-vegetarian</option>
                      <option value="jain">Jain</option>
                      <option value="eggetarian">Eggetarian</option>
                    </select>
                  </label>
                </div>
                <label>
                  Budget per order (₹)
                  <input
                    type="number"
                    name="budget"
                    min="1"
                    max="999999"
                    defaultValue="500"
                    required
                  />
                </label>
                <div>
                  <b>Allergens to avoid</b>
                  <div className="choices">
                    {[
                      "peanut",
                      "tree_nut",
                      "dairy",
                      "gluten",
                      "egg",
                      "soy",
                      "shellfish",
                    ].map((a) => (
                      <label key={a}>
                        <input type="checkbox" name="allergens" value={a} />
                        {a.replace("_", " ")}
                      </label>
                    ))}
                  </div>
                </div>
              </>
            )}
            {error && <div role="alert">{error}</div>}
            <button className="primary">
              {busy
                ? "Connecting…"
                : login
                  ? "Sign in"
                  : demo
                    ? "Start demo"
                    : "Create account"}{" "}
              <ArrowRight size={19} />
            </button>
            {login ? (
              <>
                <div className="or">or</div>
                <button
                  className="outline"
                  type="button"
                  onClick={() => change("demo")}
                >
                  <Sparkles size={18} />
                  Try a demo
                </button>
              </>
            ) : null}
            <small>
              {login ? "New to Twiggy Genie? " : ""}
              <button
                className="text"
                type="button"
                onClick={() => change(login ? "signup" : "login")}
              >
                {login ? "Create account" : "Back to sign in"}
              </button>
            </small>
          </fieldset>
        </form>
      </section>
    </main>
  );
}

function App() {
  const [token, setToken] = useState(
    () => sessionStorage.getItem("twiggy") || "",
  );
  function enter(t: string) {
    sessionStorage.setItem("twiggy", t);
    setToken(t);
  }
  function leave() {
    sessionStorage.removeItem("twiggy");
    sessionStorage.removeItem("twiggyOrder");
    setToken("");
  }
  return token ? (
    <Workspace token={token} leave={leave} />
  ) : (
    <SignIn enter={enter} />
  );
}
createRoot(document.getElementById("root")!).render(<App />);
