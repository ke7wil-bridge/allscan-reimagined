# ASR Assist: setting up a model

ASR Assist is an optional helper that answers questions about your node. It is **off by default**. Nothing is sent anywhere until you turn it on and choose a model.

Open **Menu → Admin → My Account**, then scroll down to **ASR Assist**. Tick **Turn on ASR Assist for signed-in users**, then pick how it answers:

| Choice | Cost | Where your questions go |
|---|---|---|
| **Quick answers** (default) | Free | Nowhere. Ready-made answers from your node. No AI. |
| **A cloud model** | Your own account, may charge | An AI company over the internet. |

You can use Quick answers forever and never set up anything else. Running a model on your own computer (Ollama, LM Studio) is not supported.

## Using a cloud model

You need an account with an AI company and an API key. ASR charges nothing and never sees your key's account. The company charges you, usually a few cents per hundred questions (set by them), and may keep what it receives under its own rules. **Check the company's prices first.** Set a spending limit in your account if it offers one.

Steps:

1. Make an account with a service that offers an OpenAI-compatible API. OpenAI (**platform.openai.com**) is the default. Others that work the same way include OpenRouter, Groq, Together AI and Mistral. Each shows its own address and model names in its documentation.
2. Add a few dollars of credit or a spending limit, then create an **API key** and copy it. Keep it private.
3. In ASR Assist choose **A cloud model** and fill in:
   - **Service address:** `https://api.openai.com/v1` for OpenAI, or the address your service gives you. It must start with `https://` and be a public internet address. Addresses on your own network are refused.
   - **Model name:** for example `gpt-4o-mini`, or a model name from your service.
   - **API key:** paste the key.
4. Tick what to share, then **Save**.

The key is stored on your node only, readable only by the node's web server account (not other users on the node), and is never shown again. To change it, paste a new one. To delete it, choose **Remove saved key** and Save.

A daily limit of 200 questions caps cost. When it is reached, ASR Assist stops until the next day.

## What is sent

Only the items you tick under **What may be shared with the model?** are sent, plus your question. Nothing is shared until you tick it. Passwords and keys can never be shared. Quick answers never sends anything off your node. For the most privacy, tick little, or use Quick answers.

## Turning it off

- To stop using a cloud model, choose **Quick answers** and Save.
- To turn ASR Assist off completely, untick **Turn on ASR Assist for signed-in users** and Save.
- To remove a cloud key, choose **Remove saved key** and Save.

Each action ASR Assist takes is logged as "ASR Assist: …".
