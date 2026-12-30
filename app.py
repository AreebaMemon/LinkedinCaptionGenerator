import base64
import hashlib
import hmac
import io
import re
import secrets
import time
from urllib.parse import urlencode

import requests
import streamlit as st
from groq import Groq
from PIL import Image, ImageOps

st.set_page_config(page_title="LinkedIn Caption Studio", page_icon="✍️")

LINKEDIN_VERSION = "202609"  # LinkedIn supports each version for at least 1 year
MAX_CHARS = 3000

try:
    GROQ_API_KEY = st.secrets["GROQ_API_KEY"]
    CLIENT_ID = st.secrets["LINKEDIN_CLIENT_ID"]
    CLIENT_SECRET = st.secrets["LINKEDIN_CLIENT_SECRET"]
    REDIRECT_URI = st.secrets["LINKEDIN_REDIRECT_URI"]
    MODEL = st.secrets.get("GROQ_MODEL", "openai/gpt-oss-120b")
    VISION_MODEL = st.secrets.get("GROQ_VISION_MODEL", "qwen/qwen3.8-27b")
except (KeyError, FileNotFoundError):
    st.error("Secrets are missing. Add your keys in Streamlit under Settings > Secrets.")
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
    # Unescaped special characters can cut off a post in the Posts API.
    text = re.sub(r"([\\|{}@\[\]()<>*_~])", r"\\\1", text)
    return re.sub(r"#(?!\w)", r"\\#", text)  # keep hashtags working


def prepare_image(data: bytes) -> bytes:
    """Fix rotation and shrink, so the request stays small."""
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.thumbnail((1600, 1600))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def upload_image(image: bytes) -> str:
    account = st.session_state.linkedin
    auth = {"Authorization": f"Bearer {account['token']}"}
    start = requests.post(
        "https://api.linkedin.com/rest/images?action=initializeUpload",
        headers={**auth, "Linkedin-Version": LINKEDIN_VERSION,
                 "X-Restli-Protocol-Version": "2.0.0"},
        json={"initializeUploadRequest": {"owner": account["urn"]}},
        timeout=30,
    )
    start.raise_for_status()
    value = start.json()["value"]
    requests.put(value["uploadUrl"], headers=auth, data=image, timeout=60).raise_for_status()
    return value["image"]


def publish(text: str, image: bytes | None = None) -> requests.Response:
    account = st.session_state.linkedin
    media = {"content": {"media": {"id": upload_image(image)}}} if image else {}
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
            **media,
        },
        timeout=30,
    )


# ---------- Groq ----------
def generate_caption(topic: str, tone: str, image: bytes | None = None) -> str:
    system = (
        "You write LinkedIn posts in proper English only. Return only the post, in plain text without markdown. "
        "Structure: a one-line hook, short paragraphs, 3 bullet points using •, "
        "a closing question, then 3-5 hashtags. Keep it under 1500 characters. "
        "Do not invent statistics or personal experiences."
    )
    prompt = f"Topic: {topic}\nTone: {tone}"
    if image:
        url = "data:image/jpeg;base64," + base64.b64encode(image).decode()
        content = [
            {"type": "text", "text": "Write the post about this image. "
             f"Tone: {tone}. Extra context (may be empty): {topic}"},
            {"type": "image_url", "image_url": {"url": url}},
        ]
    else:
        content = prompt
    reply = Groq(api_key=GROQ_API_KEY).chat.completions.create(
        model=VISION_MODEL if image else MODEL,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        temperature=0.7,
        max_completion_tokens=4000,
    )
    text = reply.choices[0].message.content or ""
    # Some models include their reasoning in <think> tags: never show or post it.
    return re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.S).strip()


# ---------- JavaScript topic input ----------
topic_box = st.components.v2.component(
    "topic_box",
    html="""
    <label for="topic">Topic (optional if you upload an image)</label>
    <textarea id="topic" rows="3" maxlength="300"
      placeholder="Example: Benefits of learning Python"></textarea>
    <div class="row">
      <select id="tone" aria-label="Tone">
        <option>Professional</option><option>Friendly</option><option>Storytelling</option>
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
        setTriggerValue("request", {
          topic, tone: $("tone").value,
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
        st.session_state.notice = "LinkedIn was not connected. Click Connect again."
    else:
        try:
            connect(code)
        except (requests.RequestException, KeyError):
            st.session_state.notice = "LinkedIn login failed. Check your secrets and redirect URL."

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
    st.caption("Connect first. After signing in, continue in the tab that opens.")

upload = st.file_uploader("Image (optional)", type=["jpg", "jpeg", "png"])
image = None
if upload:
    try:
        image = prepare_image(upload.getvalue())
        st.image(image, caption="This image will be used and published with your post.")
    except OSError:
        st.error("This image could not be read. Try another file.")

result = topic_box(key="topic_box", on_request_change=lambda: None)
if result.request and not (image or result.request["topic"]):
    st.warning("Enter a topic or upload an image.")
elif result.request:
    try:
        with st.spinner("Writing your caption..."):
            caption = generate_caption(**result.request, image=image)
        if caption:
            st.session_state.caption = caption
        else:
            st.warning("The response was empty. Please try again.")
    except Exception as exc:
        st.error(f"Groq error: {exc}")

if "caption" in st.session_state:
    text = st.text_area("Caption (you can edit it before publishing)", key="caption", height=350)
    st.caption(f"{len(text)} / {MAX_CHARS} characters")
    fingerprint = hashlib.sha256(text.encode() + (image or b"")).hexdigest()
    already = st.session_state.get("published") == fingerprint
    blocked = not account or not text.strip() or len(text) > MAX_CHARS or already
    if st.button("Publish to LinkedIn", type="primary", disabled=blocked):
        try:
            response = publish(text, image)
            if response.status_code == 201:
                st.session_state.published = fingerprint
                post_id = response.headers.get("x-restli-id", "")
                st.success("Published!")
                if post_id:
                    st.link_button("View post", f"https://www.linkedin.com/feed/update/{post_id}/")
            else:
                st.error(f"Publishing failed ({response.status_code}): {response.text[:300]}")
        except requests.RequestException:
            st.error("Network error. Check your LinkedIn profile before publishing again.")
    elif already:
        st.info("This caption has already been published.")
