import json
from openai import OpenAI

# --- PART A: the phone we use to call the model ---
# "client" = our phone. base_url = the number we dial.
# Local llama-server uses 127.0.0.1:8080; a cloud API uses its own address.
# (For a cloud key you'd read it from an environment variable, not hard-code it.)
client = OpenAI(base_url="http://127.0.0.1:8081/v1", api_key="no-key")

# The only words the model is allowed to return.
ROUTES = ["code", "workflow", "schedule", "remind", "strategy", "research", "unclear"]

# --- PART B: the instruction sheet we hand the model ---
SYSTEM_PROMPT = """You are a router. Read the chat and reply with EXACTLY ONE word
from this list, and nothing else:

code      - write, fix, or explain code
workflow  - build or change an n8n automation
schedule  - set something up that runs on a timer or repeats
remind    - a single one-off reminder at a specific time
strategy  - the user wants a recommendation or decision
research  - the user wants a fact looked up on the web
unclear   - you cannot tell which one

Rules:
- Decide from the WHOLE conversation, not just the last message.
  "proceed with idea 2" means nothing without the history.
- Choose by the PRIMARY thing the user wants to end up with.
  "an n8n flow with a code node" is a workflow, not code.
- If two routes seem possible, pick the deliverable. If still stuck, reply unclear.
Reply with the single word only. No punctuation, no explanation."""

# --- PART C: the recipe ---
def classify(history, message):
    transcript = "\n".join(history)                       # stitch old lines into one block
    user_block = f"Conversation so far:\n{transcript}\n\nNew message: {message}"
    response = client.chat.completions.create(
        model="local",                              # which model to ask
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},  # the instruction sheet
            {"role": "user",   "content": user_block},     # the conversation + new message
        ],
        temperature=0,
	extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    answer = response.choices[0].message.content.strip().lower()  # pull out the word
    return answer if answer in ROUTES else "unclear"              # guard: reject made-up words
