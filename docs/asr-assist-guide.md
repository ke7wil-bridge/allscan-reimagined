# ASR Assist: setting up a model

ASR Assist is an optional helper that answers questions about your node. It is **off by default**. Nothing is sent anywhere until you turn it on and choose a model.

Open **Menu → Admin → My Account**, then scroll down to **ASR Assist**. Tick **Turn on ASR Assist for signed-in users**, then pick one of three ways to answer:

| Choice | Cost | Where your questions go |
|---|---|---|
| **Quick answers** (default) | Free | Nowhere. Ready-made answers from your node. No AI. |
| **A model on your own computer** | Free | Your own computer on your own network. |
| **A cloud model** | Your own account, may charge | An AI company over the internet. |

You can use Quick answers forever and never set up anything else.

## Option A: a model on your own computer (Ollama)

The model runs on your computer, not on the node. The computer must be on, and the node must be able to reach it over your network.

**Hardware needed.** A small machine such as a Raspberry Pi will not run a local model well. Do not run one on a small node. The model needs a few gigabytes of spare memory (RAM) on top of what the node already uses, and a GPU makes answers much quicker. Without a GPU, answers can take many seconds each. ASR Assist gives up after about 30 seconds and says "The model took too long to answer." In our test, a 2-core, 2 GB machine with no GPU running the tiny `llama3.2:1b` model answered one question and timed out on the next ones. A model that small also tends to answer in broken text instead of running actions, so use the sizes below or larger.

**Docker.** If your node runs in Docker, run Ollama in its own container or on another machine, and point ASR Assist at that address. Do not run it on a small node.

Pick a model that fits your computer:

- **Llama 3.2 3B** (`llama3.2`): about 2 GB download, about 3 GB of memory.
- **Qwen 2.5 7B** (`qwen2.5:7b`): about 4.7 GB download, about 8 GB of memory.

Steps:

1. On your computer, download Ollama from **ollama.com** and install it (Windows, Mac or Linux).
2. Open a terminal (Windows: Command Prompt or PowerShell) and get a model:
   ```
   ollama pull llama3.2
   ```
3. Let the node reach it. By default Ollama only listens on the computer itself. Make it listen on your network: set the environment variable `OLLAMA_HOST` to `0.0.0.0` and restart Ollama. (Mac/Linux: `OLLAMA_HOST=0.0.0.0 ollama serve`. Windows: add `OLLAMA_HOST` = `0.0.0.0` in System Environment Variables, then quit and reopen Ollama.) Only do this on a network you trust, such as your home network. Do not forward this port from your router.
4. Find your computer's address on your network (for example `192.168.1.20`). Give the computer a fixed address in your router so it does not change.
5. In ASR Assist choose **A model on your own computer** and fill in:
   - **Address of your model:** `http://192.168.1.20:11434/v1` (use your computer's address; `11434` is Ollama's port). `localhost` and `127.0.0.1` are refused because they mean the node itself.
   - **Model name:** exactly what you pulled, for example `llama3.2`.
6. Tick only the items you are happy to share (see "What is sent" below), then **Save**.
7. Ask ASR Assist a question. The first answer can be slow while the model loads.

If it says it cannot reach the model: check the computer is on, Ollama is running, the address and port are right, and the computer's firewall allows port 11434 from your network.

### Alternative: LM Studio

1. Download LM Studio from **lmstudio.ai** and install it.
2. In LM Studio, search for and download a model (for example Llama 3.2 3B or Qwen 2.5 7B). Pick one that says it supports tools.
3. Open the **Developer** tab, load the model, turn on **Serve on Local Network**, and start the server. It shows its address, usually port `1234`.
4. In ASR Assist choose **A model on your own computer**.
   - **Address:** `http://192.168.1.20:1234/v1` (your computer's address).
   - **Model name:** the model name LM Studio shows for the loaded model.
5. Tick what to share, then **Save**.

Any other program that offers an OpenAI-style address ending in `/v1` also works. Choose **A model on your own computer** for these. The **cloud** option only accepts public `https://` addresses, so it refuses Ollama and LM Studio on your network.

## Option B: a cloud model

You need an account with an AI company and an API key. ASR charges nothing and never sees your key's account. The company charges you, usually a few cents per hundred questions (set by them), and may keep what it receives under its own rules. **Check the company's prices first.** Set a spending limit in your account if it offers one.

Steps:

1. Make an account with a service that offers an OpenAI-compatible API. OpenAI (**platform.openai.com**) is the default. Others that work the same way include OpenRouter, Groq, Together AI and Mistral. Each shows its own address and model names in its documentation.
2. Add a few dollars of credit or a spending limit, then create an **API key** and copy it. Keep it private.
3. In ASR Assist choose **A cloud model** and fill in:
   - **Service address:** `https://api.openai.com/v1` for OpenAI, or the address your service gives you. It must start with `https://`.
   - **Model name:** for example `gpt-4o-mini`, or a model name from your service.
   - **API key:** paste the key.
4. Tick what to share, then **Save**.

The key is stored on your node only, readable only by the node's web server account (not other users on the node), and is never shown again. To change it, paste a new one. To delete it, choose **Remove saved key** and Save.

A daily limit of 200 questions caps cost. When it is reached, ASR Assist stops until the next day.

## What is sent

Only the items you tick under **What may be shared with the model?** are sent, plus your question. Nothing is shared until you tick it. Passwords and keys can never be shared. Quick answers never sends anything off your node. For the most privacy, tick little, or use Quick answers or a model on your own computer.

## Turning it off

- To stop using a model, choose **Quick answers** and Save.
- To turn ASR Assist off completely, untick **Turn on ASR Assist for signed-in users** and Save.
- To remove a cloud key, choose **Remove saved key** and Save.

Each action ASR Assist takes is logged as "ASR Assist: …".
