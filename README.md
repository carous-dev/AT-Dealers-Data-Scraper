# 📦 Carous Leader Project Setup Guide

This guide helps you install and run the **Carous Leader scraper project** on **macOS** or **Windows** — smoothly.

---

## 🖥️ macOS Setup

### 1️⃣ Clone or download the project

```bash
git clone https://github.com/CAROUS-LIMITED/carous-leader.git
cd carous-leader
```

### 2️⃣ Check if Python is installed

```bash
python3 --version
```

If Python is **not installed**, run:

```bash
brew install python3
```

### 3️⃣ Create a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 4️⃣ Install dependencies

```bash
pip install -r requirements.txt
```

### 5️⃣ Configure `.env` file

Create a `.env` file with:

```bash
CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
```

### 6️⃣ Run the project

```bash
python carous_leader.py
```

---

## 🖥️ Windows Setup

### 1️⃣ Clone or download the project

```bash
git clone https://github.com/CAROUS-LIMITED/carous-leader.git
cd carous-leader
```

### 2️⃣ Check if Python is installed

```bash
python --version
```

If Python is **not installed**:

* Download & install 👉 [python.org/downloads/windows](https://www.python.org/downloads/windows/)
* ✅ Ensure you tick **"Add Python to PATH"** during installation!

### 3️⃣ Create a virtual environment

```bash
python -m venv .venv
.venv\Scripts\activate
```

### 4️⃣ Install dependencies

```bash
pip install -r requirements.txt
```

### 5️⃣ Configure `.env` file

Create a `.env` file with:

```bash
CHROME_PATH="C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
```

### 6️⃣ Run the project

```bash
bash run.sh
```

---

## ⚙️ (Optional) Auto-generate `.env` file

```bash
# macOS
echo 'CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"' > .env

# Windows (Git Bash)
echo 'CHROME_PATH="C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"' > .env
```

---

✅ You’re ready to scrape!

---

## 🚀 Smart `run.sh` script

This script auto-detects OS and launches Chrome correctly:

```bash
#!/bin/bash

# Load .env if exists
if [ -f .env ]; then
  export $(grep -v '^#' .env | xargs)
fi

# Check OS
OS="$(uname)"

if [[ "$OS" == "Darwin" ]]; then
  PYTHON=python3
else
  PYTHON=python
fi

# Check Python installed
if ! command -v $PYTHON &> /dev/null; then
  echo "Error: Python is not installed. Please install it first."
  exit 1
fi

# Activate venv
if [[ "$OS" == "Darwin" ]]; then
  source .venv/bin/activate
else
  source .venv/Scripts/activate
fi

# Run project
$PYTHON carous_leader.py
```

> ✅ Place this in `run.sh` and make executable on macOS:
>
> ```bash
> chmod +x run.sh
> ```
