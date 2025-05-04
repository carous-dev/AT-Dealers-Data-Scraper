# 📦 **Carous Leader Project Setup Guide**

This guide will help you set up and run the Carous Leader scraper project — whether you're on **macOS** or **Windows**.

---

## 🖥️ **macOS Setup**

### 1️⃣ Install Python (if not installed)

* Open Terminal and run:

  ```bash
  brew install python3
  ```
* Confirm installation:

  ```bash
  python3 --version
  ```

### 2️⃣ Clone or download project

```bash
cd ~/Projects
git clone https://github.com/your-repo/carous-leader.git
cd carous-leader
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
bash run.sh
```

---

## 🖥️ **Windows Setup**

### 1️⃣ Install Python (if not installed)

* Download and install Python: [https://www.python.org/downloads/windows/](https://www.python.org/downloads/windows/)
* During install **ensure "Add Python to PATH" is checked**
* Confirm installation:

```bash
python --version
```

### 2️⃣ Open terminal and navigate to project folder

```bash
cd F:\projects\carous-leader
```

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

✅ You are ready to scrape!

---

## (Optional) Generate `.env` file automatically

Run this command to auto-create the `.env` file:

```bash
# macOS
echo "CHROME_PATH=\"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome\"" > .env

# Windows (Git Bash)
echo "CHROME_PATH=\"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe\"" > .env
```

## (Optional) Auto-run script

If you want, I can provide a **run.sh** that auto-detects OS and launches correctly.
