// Small vanilla-JS client. All text is inserted with textContent (no innerHTML) to avoid XSS.
const $ = (id) => document.getElementById(id);
let threadId = null;
let renderedCount = 0;

async function api(path, options = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.json();
}

function addMessage(role, text, meta) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  if (meta) {
    const m = document.createElement("span");
    m.className = "meta";
    m.textContent = meta;
    div.appendChild(m);
  }
  $("messages").appendChild(div);
  $("messages").scrollTop = $("messages").scrollHeight;
}

async function refreshTrace() {
  if (!threadId) return;
  const events = await api(`/api/events/${threadId}`);
  $("trace").replaceChildren(...events.map((e) => {
    const li = document.createElement("li");
    const detail = e.kind === "tool_call" ? `${e.data.tool}(${JSON.stringify(e.data.args)})`
      : JSON.stringify(e.data);
    li.textContent = `${e.kind}: ${detail}`;
    return li;
  }));
}

async function refreshHistory() {
  // Picks up messages added outside the chat call, such as a manager's decision.
  if (!threadId) return;
  const history = await api(`/api/history/${threadId}`);
  history.slice(renderedCount).forEach((m) => addMessage(m.role, m.content));
  renderedCount = history.length;
}

async function refreshApprovals() {
  const pending = await api("/api/reviews");
  if (!pending.length) {
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "No claims waiting for review.";
    $("approvals").replaceChildren(p);
    return;
  }
  $("approvals").replaceChildren(...pending.map((r) => {
    const card = document.createElement("div");
    card.className = "card";
    card.textContent = `${r.id} · ${r.policy_number} · ${r.claim_type} at ${r.hospital_name}, ₹${r.amount_inr.toLocaleString("en-IN")} on ${r.incident_date}: ${r.description}`;
    const actions = document.createElement("div");
    actions.className = "actions";
    for (const [label, approved] of [["Approve", true], ["Reject", false]]) {
      const b = document.createElement("button");
      b.textContent = label;
      if (!approved) b.className = "secondary";
      b.onclick = async () => {
        await api(`/api/reviews/${r.id}`, { method: "POST",
          body: JSON.stringify({ approved, reviewer: "Medical claims adjuster (demo)" }) });
        await Promise.all([refreshApprovals(), refreshHistory(), refreshTrace()]);
      };
      actions.appendChild(b);
    }
    card.appendChild(actions);
    return card;
  }));
}

async function send(event) {
  event.preventDefault();
  const text = $("message").value.trim();
  if (!text) return;
  $("message").value = "";
  addMessage("user", text);
  try {
    const out = await api("/api/chat", { method: "POST",
      body: JSON.stringify({ policy_number: $("employee").value, message: text, thread_id: threadId }) });
    threadId = out.thread_id;
    addMessage("assistant", out.reply, out.route ? `routed to: ${out.route}` : "blocked by guardrail");
    renderedCount += out.blocked ? 0 : 2;
  } catch (err) {
    addMessage("assistant", `Error: ${err.message}`);
  }
  await Promise.all([refreshTrace(), refreshApprovals()]);
}

function newCase() {
  threadId = null;
  renderedCount = 0;
  $("messages").replaceChildren();
  $("trace").replaceChildren();
}

async function start() {
  const [health, employees] = await Promise.all([api("/api/health"), api("/api/policies")]);
  $("runtime").textContent = health.runtime;
  $("employee").replaceChildren(...employees.map((e) => {
    const o = document.createElement("option");
    o.value = e.policy_number;
    o.textContent = `${e.holder} (${e.policy_number}, ${e.type})`;
    return o;
  }));
  $("employee").onchange = newCase;
  $("chat-form").onsubmit = send;
  $("new-case").onclick = newCase;
  await refreshApprovals();
  setInterval(() => { refreshApprovals(); refreshHistory(); }, 5000);
}

start();
