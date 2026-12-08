# Installing SAPL and running the demo

These steps are for **Windows with WSL (Ubuntu)**. macOS and Linux notes are at the end.
Paste the commands one block at a time.

## 1. One-time tools (skip if already installed)

```bash
sudo apt update
sudo apt install -y unzip python3-venv python3-pip
```

## 2. Get the code

Download `sapl-full.zip` in Windows (it lands in your Downloads folder), then in the WSL terminal
(replace `gerri` with your Windows user name):

```bash
cd ~
cp /mnt/c/Users/gerri/Downloads/sapl-full.zip ~/
unzip sapl-full.zip
cd sapl
```

**Already have an older `~/sapl`?** Keep its saved Gemini answers, then swap in the new code:
```bash
cd ~
mv sapl sapl-old
cp /mnt/c/Users/gerri/Downloads/sapl-full.zip ~/ && unzip sapl-full.zip
cp -r sapl-old/.cache sapl/ 2>/dev/null; cp -r sapl-old/logs sapl/ 2>/dev/null
cd sapl
```

## 3. Install the Python packages

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m pytest -q
```
The last line must end with **`293 passed`**.

From now on, every new terminal starts with:
```bash
cd ~/sapl && source .venv/bin/activate
```

## 4. Connect to Gemini (only needed for the live AI steps)

Skip this section if you only want steps 1–7 of the demo; they work without it.

1. Install the Google Cloud CLI (one time):
   ```bash
   sudo apt install -y apt-transport-https ca-certificates gnupg curl
   curl https://packages.cloud.google.com/apt/doc/apt-key.gpg | sudo gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg
   echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" | sudo tee /etc/apt/sources.list.d/google-cloud-sdk.list
   sudo apt update && sudo apt install -y google-cloud-cli
   ```
2. Log in with a Google account that has access to project `cs415-507321`
   (the project owner adds teammates under IAM with the role **Vertex AI User**):
   ```bash
   gcloud auth login
   gcloud config set project cs415-507321
   gcloud auth application-default login
   gcloud auth application-default set-quota-project cs415-507321
   ```
3. Save the settings:
   ```bash
   cat >> ~/.bashrc <<'EOF'
   export GOOGLE_CLOUD_PROJECT=cs415-507321
   export GOOGLE_CLOUD_LOCATION=global
   export GOOGLE_GENAI_USE_VERTEXAI=True
   export SAPL_MODEL=gemini-3.8-flash
   EOF
   source ~/.bashrc
   ```
4. Test it:
   ```bash
   cd ~/sapl && source .venv/bin/activate
   python -m sapl sandbox init
   python -m sapl ask "How many orders over \$1000 do we have?" --grant 'READ_DB'
   ```
   Expected: Gemini's plan, `ACCEPTED`, and a result of `3`.

## 5. Run the demo

```bash
cd ~/sapl && source .venv/bin/activate
python -m sapl demo --live
```
Press **Enter** between steps. Variants:

| Command | Use it when |
|---|---|
| `python -m sapl demo` | no Gemini needed (steps 1–7 only) |
| `python -m sapl demo --live` | full demo with live Gemini (steps 1–9) |
| `python -m sapl demo --live --offline` | no internet: replays Gemini's saved answers |
| add `--no-pause` | run straight through without pressing Enter |

**Before presenting**, run `python -m sapl demo --live` once with internet, so the
`--offline` backup has Gemini's answers saved.

## Troubleshooting

| You see | Fix |
|---|---|
| `python: command not found` | you forgot `source .venv/bin/activate` |
| `No module named ...` | run `pip install -r requirements.txt` inside the venv |
| `GOOGLE_CLOUD_PROJECT is not set` | `source ~/.bashrc` (section 4, step 3) |
| `404 NOT_FOUND` model | `export SAPL_MODEL=gemini-3.5-flash-lite` (the model was retired) |
| `403 PERMISSION_DENIED` | enable the Vertex AI API on the project; check your IAM role |
| `credentials` error | `gcloud auth application-default login` |
| `E_CACHE_MISS` with `--offline` | that request was never recorded; run once without `--offline` |
| program seems frozen | `[Enter] to continue` → press Enter; `waiting for gemini...` → wait up to 90 s |

## macOS / Linux

Same steps without the `/mnt/c/...` path: unzip wherever you downloaded the zip. On macOS install Python
with `brew install python` and the Cloud CLI with `brew install --cask google-cloud-sdk`
(skip the `apt` lines).
