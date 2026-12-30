import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import urlencode

import requests
import streamlit as st
from groq import Groq

st.set_page_config(page_title="LinkedIn Caption Studio", page_icon="✍️")

LINKEDIN_VERSION = "202609"  # LinkedIn har version ko kam az kam 1 saal chalata hai
MAX_CHARS = 3000

try:
    GROQ_API_KEY = st.secrets["GROQ_API_KEY"]
    CLIENT_ID = st.secrets["LINKEDIN_CLIENT_ID"]
    CLIENT_SECRET = st.secrets["LINKEDIN_CLIENT_SECRET"]
    REDIRECT_URI = st.secrets["LINKEDIN_REDIRECT_URI"]
    MODEL = st.secrets.get("GROQ_MODEL", "openai/gpt-oss-120b")
except (KeyError, FileNotFoundError):
    st.error("Secrets missing hain. Streamlit ki Settings > Secrets mein keys add karein.")
    st.stop()


# ---------- LinkedIn OAuth ----------
def sign(value: str) -> str:
    return hmac.new(CLIENT_SECRET.encode(), value.encode(), hashlib.sha256).hexdigest()


def make_state() -> str:
    value = f"{int(time.time())}.{secrets.token_hex(8)}"
    return f"{value}.{sign(value)}"


def valid_state(state: str) -> bool:
    value, _, signature = state.rpartition(".")
    if not hmac.compare_digest(sign(value).encode(), signature.encode()):
        return False
    return time.time() - int(value.split(".")[0]) < 600


def auth_url() -> str:
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": "openid profile w_member_social",
        "state": make_state(),
    }
    return "https://www.linkedin.com/oauth/v2/authorization?" + urlencode(params)


def connect(code: str) -> None:
    token = requests.post(
        "https://www.linkedin.com/oauth/v2/accessToken",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
        },
        timeout=20,
    )
    token.raise_for_status()
    access = token.json()["access_token"]
    user = requests.get(
        "https://api.linkedin.com/v2/userinfo",
        headers={"Authorization": f"Bearer {access}"},
        timeout=20,
    )
    user.raise_for_status()
    st.session_state.linkedin = {
        "token": access,
        "urn": f"urn:li:person:{user.json()['sub']}",
        "name": user.json().get("name", "LinkedIn user"),
    }


def escape_commentary(text: str) -> str:
    # Posts API mein special characters escape na hon to post kat sakti hai.
    text = re.sub(r"([\\|{}@\[\]()<>*_~])", r"\\\1", text)
    return re.sub(r"#(?!\w)", r"\\#", text)  # hashtags kaam karte rahein


def publish(text: str) -> requests.Response:
    account = st.session_state.linkedin
    return requests.post(
        "https://api.linkedin.com/rest/posts",
        headers={
            "Authorization": f"Bearer {account['token']}",
            "Linkedin-Version": LINKEDIN_VERSION,
            "X-Restli-Protocol-Version": "2.0.0",
        },
        json={
            "author": account["urn"],
            "commentary": escape_commentary(text),
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": [],
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        },
        timeout=30,
    )


# ---------- Groq ----------
def generate_caption(topic: str, tone: str, language: str) -> str:
    system = (
        "You write LinkedIn posts. Return only the post, in plain text without markdown. "
        "Structure: a one-line hook, short paragraphs, 3 bullet points using •, "
        "a closing question, then 3-5 hashtags. Keep it under 1500 characters. "
        "Do not invent statistics or personal experiences."
    )
    reply = Groq(api_key=GROQ_API_KEY).chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": f"Topic: {topic}\nTone: {tone}\nLanguage: {language}"},
        ],
        temperature=0.7,
        max_completion_tokens=2000,
    )
    return (reply.choices[0].message.content or "").strip()


# ---------- JavaScript topic input ----------
topic_box = st.components.v2.component(
    "topic_box",
    html="""
    <label for="topic">Post ka topic</label>
    <textarea id="topic" rows="3" maxlength="300"
      placeholder="Misal: Python seekhne ke fayde"></textarea>
    <div class="row">
      <select id="tone" aria-label="Tone">
        <option>Professional</option><option>Friendly</option><option>Storytelling</option>
      </select>
      <select id="language" aria-label="Language">
        <option>English</option><option>Roman Urdu</option><option>Urdu</option>
      </select>
      <button id="go">Generate caption</button>
    </div>
    """,
    css="""
    label { display:block; margin-bottom:6px; font-weight:600; }
    textarea, select { box-sizing:border-box; padding:10px; font:inherit;
      color:var(--st-text-color); background:var(--st-secondary-background-color);
      border:1px solid var(--st-border-color); border-radius:6px; }
    textarea { width:100%; }
    .row { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }
    button { padding:10px 18px; font:inherit; font-weight:600; color:#fff;
      background:#0a66c2; border:0; border-radius:20px; cursor:pointer; }
    """,
    js="""
    export default function ({ parentElement, setTriggerValue }) {
      const $ = (id) => parentElement.querySelector("#" + id);
      $("go").onclick = () => {
        const topic = $("topic").value.trim();
        if (!topic) { $("topic").focus(); return; }
        setTriggerValue("request", {
          topic, tone: $("tone").value, language: $("language").value,
        });
      };
    }
    """,
)

# ---------- UI ----------
params = st.query_params
if "code" in params or "error" in params:
    code, state = params.get("code"), params.get("state", "")
    st.query_params.clear()
    if not code or not valid_state(state):
        st.session_state.notice = "LinkedIn connect nahi hua. Dobara Connect dabayein."
    else:
        try:
            connect(code)
        except (requests.RequestException, KeyError):
            st.session_state.notice = "LinkedIn login fail hua. Secrets aur redirect URL check karein."

st.title("LinkedIn Caption Studio")
if "notice" in st.session_state:
    st.error(st.session_state.pop("notice"))

account = st.session_state.get("linkedin")
if account:
    st.success(f"Connected: {account['name']}")
    if st.button("Disconnect"):
        del st.session_state.linkedin
        st.rerun()
else:
    st.link_button("Connect LinkedIn", auth_url(), type="primary")
    st.caption("Pehle connect karein. LinkedIn ke baad jo tab khule, usi mein kaam karein.")

result = topic_box(key="topic_box", on_request_change=lambda: None)
if result.request:
    try:
        with st.spinner("Caption ban raha hai..."):
            caption = generate_caption(**result.request)
        if caption:
            st.session_state.caption = caption
        else:
            st.warning("Khali jawab aaya. Dobara try karein.")
    except Exception as exc:
        st.error(f"Groq error: {exc}")

if "caption" in st.session_state:
    text = st.text_area("Caption (publish se pehle edit kar sakte hain)", key="caption", height=350)
    st.caption(f"{len(text)} / {MAX_CHARS} characters")
    already = st.session_state.get("published") == text
    blocked = not account or not text.strip() or len(text) > MAX_CHARS or already
    if st.button("Publish to LinkedIn", type="primary", disabled=blocked):
        try:
            response = publish(text)
            if response.status_code == 201:
                st.session_state.published = text
                post_id = response.headers.get("x-restli-id", "")
                st.success("Published!")
                if post_id:
                    st.link_button("Post dekhein", f"https://www.linkedin.com/feed/update/{post_id}/")
            else:
                st.error(f"Publish fail ({response.status_code}): {response.text[:300]}")
        except requests.RequestException:
            st.error("Network error. Dobara publish se pehle apni LinkedIn profile check karein.")
    elif already:
        st.info("Yeh caption publish ho chuka hai.")
