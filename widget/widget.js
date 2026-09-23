/**
 * Support Agent Widget — drop this script tag into any web page:
 *
 *   <script src="https://your-service.example.com/widget/widget.js"
 *           data-api-base="https://your-service.example.com"
 *           data-client-id="demo-web"
 *           data-api-key="demo-secret-key"></script>
 *
 * It renders a floating chat bubble in the bottom-right corner and talks
 * to the support agent microservice over its REST API. No frameworks required.
 */
(function () {
  const scriptTag = document.currentScript;
  const API_BASE = (scriptTag.dataset.apiBase || "").replace(/\/+$/, ""); // strip trailing slash(es)
  const CLIENT_ID = scriptTag.dataset.clientId;
  const API_KEY = scriptTag.dataset.apiKey;

  if (!API_BASE || !CLIENT_ID || !API_KEY) {
    console.error("[support-widget] missing data-api-base / data-client-id / data-api-key");
    return;
  }

  let conversationId = localStorage.getItem("support_widget_conv_id") || null;

  // The script tag can legitimately end up in <head> before <body> exists
  // (e.g. framework index.html templates), so don't touch the DOM until
  // it's actually there.
  function whenBodyReady(fn) {
    if (document.body) {
      fn();
    } else {
      document.addEventListener("DOMContentLoaded", fn);
    }
  }

  whenBodyReady(function () {
    mountWidget();
  });

  function mountWidget() {

  const style = document.createElement("style");
  style.textContent = `
    #sw-bubble { position: fixed; bottom: 20px; right: 20px; width: 56px; height: 56px;
      border-radius: 50%; background: #5B4FE9; color: #fff; display: flex; align-items: center;
      justify-content: center; cursor: pointer; box-shadow: 0 4px 14px rgba(0,0,0,.2); z-index: 999999; font-size: 24px; }
    #sw-panel { position: fixed; bottom: 88px; right: 20px; width: 440px; max-height: 580px;
      background: #fff; border-radius: 12px; box-shadow: 0 8px 30px rgba(0,0,0,.2); display: none;
      flex-direction: column; overflow: hidden; z-index: 999999; font-family: -apple-system, sans-serif; }
    #sw-header { background: #5B4FE9; color: #fff; padding: 12px 16px; font-weight: 600;
      display: flex; align-items: center; justify-content: space-between; }
    #sw-close { border: none; background: transparent; color: #fff; font-size: 22px; line-height: 1;
      padding: 0 2px; cursor: pointer; opacity: .85; }
    #sw-close:hover { opacity: 1; }
    #sw-messages { flex: 1; overflow-y: auto; padding: 12px; font-size: 14px; padding-top: 35px; padding-bottom: 35px; }
    #sw-messages .msg { margin-bottom: 10px; line-height: 1.4; }
    #sw-messages .user { text-align: right; color: #222; }
    #sw-messages .assistant { text-align: left; color: #333; }
    #sw-messages .bubble { display: inline-block; padding: 8px 12px; border-radius: 10px; max-width: 85%; }
    #sw-messages .user .bubble { background: #5B4FE9; color: #fff; }
    #sw-messages .assistant .bubble { background: #f1f1f4; }
    #sw-input-row { display: flex; border-top: 1px solid #eee; }
    #sw-input { flex: 1; border: none; padding: 10px 12px; font-size: 14px; outline: none; }
    #sw-send { border: none; background: #5B4FE9; color: #fff; padding: 0 16px; cursor: pointer; }
  `;
  document.head.appendChild(style);

  const bubble = document.createElement("div");
  bubble.id = "sw-bubble";
  bubble.innerText = "💬";

  const panel = document.createElement("div");
  panel.id = "sw-panel";
  panel.innerHTML = `
    <div id="sw-header"><span>Support</span><button id="sw-close" type="button" aria-label="Close support chat">×</button></div>
    <div id="sw-messages"></div>
    <div id="sw-input-row">
      <input id="sw-input" type="text" placeholder="Type a message..." />
      <button id="sw-send">Send</button>
    </div>
  `;

  document.body.appendChild(bubble);
  document.body.appendChild(panel);

  const messagesEl = panel.querySelector("#sw-messages");
  const inputEl = panel.querySelector("#sw-input");
  const sendBtn = panel.querySelector("#sw-send");
  const closeBtn = panel.querySelector("#sw-close");

  bubble.addEventListener("click", () => {
    panel.style.display = panel.style.display === "flex" ? "none" : "flex";
  });

  closeBtn.addEventListener("click", () => {
    panel.style.display = "none";
  });

  function addMessage(role, text) {
    const row = document.createElement("div");
    row.className = `msg ${role}`;
    row.innerHTML = `<span class="bubble"></span>`;
    row.querySelector(".bubble").innerText = text;
    messagesEl.appendChild(row);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  async function sendMessage() {
    const text = inputEl.value.trim();
    if (!text) return;
    inputEl.value = "";
    addMessage("user", text);

    try {
      const res = await fetch(`${API_BASE}/v1/chat/message`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Client-Id": CLIENT_ID,
          "X-Api-Key": API_KEY,
        },
        body: JSON.stringify({
          message: text,
          conversation_id: conversationId,
          channel: "web",
        }),
      });

      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      conversationId = data.conversation_id;
      localStorage.setItem("support_widget_conv_id", conversationId);

      addMessage("assistant", data.reply);
      if (data.escalated) {
        addMessage("assistant", "I've flagged this for a member of our team — they'll follow up shortly.");
      }
    } catch (err) {
      addMessage("assistant", err);
      console.error("[support-widget]", err);
    }
  }

  sendBtn.addEventListener("click", sendMessage);
  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendMessage();
  });
  } // end mountWidget
})();
