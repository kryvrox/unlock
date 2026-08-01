# UNLOCK Deployment Guide for Windows Users

## Option 1: Railway.app (RECOMMENDED - Easiest)

Railway.app is perfect for Windows users: click a few buttons, connect GitHub, and you're live.

### Step 1: Prepare Your Code

First, create a `requirements.txt` file in the backend folder:

```bash
cd C:\Users\Mwanja\Downloads\unlock-app\backend
```

Create a file called `requirements.txt` with this content:

```
Flask==3.1.3
Werkzeug==3.1.8
requests==2.34.2
gunicorn==22.0.0
psycopg2-binary==2.9.9
python-dotenv==1.0.0
```

### Step 2: Create Procfile

In the same `backend` folder, create a file called `Procfile` (no extension):

```
web: gunicorn -w 4 -b 0.0.0.0:$PORT app:app
```

### Step 3: Create .env.example

Create `.env.example` in backend folder (so Railway knows what variables are needed):

```
DATABASE_URL=postgresql://user:password@localhost/unlock
FLASK_ENV=production
SECRET_KEY=your-secret-key
ANTHROPIC_API_KEY=your-api-key-optional
```

### Step 4: Update app.py for Production

Open `C:\Users\Mwanja\Downloads\unlock-app\backend\app.py` and find the line:

```python
app = Flask(__name__, static_folder=STATIC_DIR)
app.run(host="127.0.0.1", port=8000, debug=False)
```

Change it to:

```python
app = Flask(__name__, static_folder=STATIC_DIR)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port, debug=False)
```

### Step 5: Push to GitHub

If you haven't already, create a GitHub account and push your code:

```bash
cd C:\Users\Mwanja\Downloads\unlock-app
git init
git add .
git commit -m "Initial commit: UNLOCK compliance calendar"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/unlock.git
git push -u origin main
```

(Replace `YOUR_USERNAME` with your actual GitHub username)

### Step 6: Deploy on Railway.app

1. Go to [railway.app](https://railway.app)
2. Sign up with GitHub (click "Sign in with GitHub")
3. Click "New Project" → "Deploy from GitHub repo"
4. Select your `unlock` repository
5. Railway will ask which folder to deploy from → select `backend`
6. Click "Deploy"
7. Railway will automatically:
   - Install dependencies from `requirements.txt`
   - Create a PostgreSQL database
   - Run your app with Gunicorn
   - Give you a live URL

### Step 7: Set Environment Variables

1. In Railway dashboard, go to your project
2. Click "Variables" tab
3. Add these variables:
   - `FLASK_ENV` = `production`
   - `SECRET_KEY` = (generate with: `python -c "import secrets; print(secrets.token_hex(32))"`)
   - `ANTHROPIC_API_KEY` = (optional, leave blank if not using)

4. Railway automatically sets `DATABASE_URL` for PostgreSQL

### Step 8: Verify Deployment

Once Railway finishes deploying (you'll see ✓ checks):

1. Click the "Deployments" tab and copy your live URL (looks like `https://unlock-production.railway.app`)
2. Test it: Open `https://unlock-production.railway.app` in your browser
3. You should see the UNLOCK landing page

**Your app is now LIVE!** Share the URL with customers.

---

## Option 2: Render.com (Also Easy)

If Railway doesn't work for you, Render.com is similar:

1. Go to [render.com](https://render.com)
2. Sign up with GitHub
3. Click "New +" → "Web Service"
4. Connect your GitHub repo
5. Set Root Directory: `backend`
6. Build Command: `pip install -r requirements.txt`
7. Start Command: `gunicorn -w 4 -b 0.0.0.0:$PORT app:app`
8. Add Environment Variables (same as Railway)
9. Click "Create Web Service"

---

## Option 3: PythonAnywhere (No GitHub Needed)

PythonAnywhere is designed for Python and works well on Windows:

1. Go to [pythonanywhere.com](https://www.pythonanywhere.com)
2. Sign up (free account available)
3. Upload your `backend` folder via web interface
4. Go to "Web apps" → "Add a new web app"
5. Select "Flask" and Python 3.11
6. Use their file editor to update paths
7. Reload web app
8. You get a free URL: `yourname.pythonanywhere.com`

---

## Option 4: Local Windows Development (For Testing)

If you want to test locally before deploying:

### Install Python & Dependencies

1. Download Python 3.11+ from [python.org](https://www.python.org)
2. Install (check "Add Python to PATH")
3. Open PowerShell and navigate to backend:

```powershell
cd "C:\Users\Mwanja\Downloads\unlock-app\backend"
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Run Locally

```powershell
python app.py
```

Open `http://localhost:8000` in your browser.

---

## Quick Deployment Comparison

| Platform | Ease | Free Tier | Setup Time | Custom Domain |
|----------|------|-----------|-----------|---------------|
| **Railway** | ⭐⭐⭐⭐⭐ | $5 credit | 5 min | Yes ($10/month) |
| **Render** | ⭐⭐⭐⭐ | Free (but slow) | 10 min | Yes |
| **PythonAnywhere** | ⭐⭐⭐ | Free | 15 min | Yes ($5/month) |
| **DigitalOcean** | ⭐⭐ | None (starts $6/mo) | 30 min | Yes |

**Recommendation: Use Railway.app** ← Go with this one

---

## After Deployment

### 1. Get a Real Domain

Buy a domain from:
- Namecheap ($2/year)
- GoDaddy ($10/year)
- Google Domains ($12/year)

### 2. Point Domain to Your App

**On Railway.app:**
1. Go to your project settings
2. Click "Domain"
3. Add custom domain (e.g., `unlock.app`)
4. Copy the DNS records
5. Go to your domain registrar and paste DNS records
6. Wait 5-10 minutes for DNS to propagate

**On Render:**
1. Project settings → Custom Domain
2. Add your domain
3. Update DNS records at your registrar

### 3. Create Landing Page

Replace `C:\Users\Mwanja\Downloads\unlock-app\backend\static\index.html` hero section with:

```html
<section class="hero" id="hero">
    <h1>Compliance Calendar for Kenya</h1>
    <p class="sub">Never miss a PAYE deadline. See all your filing obligations in one place.</p>
    
    <div class="box" style="max-width:500px;margin:0 auto;">
        <h3 style="margin-top:0;font-family:var(--serif);font-size:18px;">Get Early Access</h3>
        <input type="email" id="earlyAccessEmail" placeholder="your@email.com" 
               style="width:100%;padding:10px;border:1px solid var(--line);border-radius:6px;margin-bottom:10px;">
        <button class="primary" style="width:100%;">Join Waitlist</button>
    </div>
    
    <p style="color:var(--slate);margin-top:30px;font-size:14px;">
        First 100 customers get <strong>3 months free</strong>
    </p>
</section>
```

### 4. Setup Email for Signups

Add this to `app.py` to capture early access emails:

```python
@app.post("/early-access")
def early_access():
    body = request.get_json() or {}
    email = body.get("email", "").strip()
    if not email:
        return {"error": "Email required"}, 400
    
    # TODO: Save to database or send to yourself
    print(f"Early access signup: {email}")
    return {"success": True}
```

### 5. Set Up Email Notifications

Use **SendGrid** (free tier: 100 emails/day):

1. Sign up at [sendgrid.com](https://sendgrid.com)
2. Get API key
3. Add to Railway environment variables: `SENDGRID_API_KEY`
4. Use it in Python:

```python
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail

message = Mail(
    from_email="hello@unlock.app",
    to_emails="you@example.com",
    subject="New Early Access Signup",
    html_content=f"Email: {email}"
)

sg = SendGridAPIClient(os.environ.get('SENDGRID_API_KEY'))
sg.send(message)
```

---

## Testing Your Deployment

Once live, test these URLs:

```
https://your-domain.com/                    ← Homepage
https://your-domain.com/goals               ← Goals API
https://your-domain.com/health              ← Health check
```

---

## Troubleshooting

**"Cannot find module 'obligations'"**
- Make sure `requirements.txt` includes all dependencies
- Check that backend folder has all .py files

**"Application error" on Railway**
1. Go to Railway dashboard
2. Click "Logs" tab
3. Scroll down to see error messages
4. Common issues:
   - Missing `requirements.txt`
   - Missing `Procfile`
   - Wrong root directory

**Database connection error**
- Railway auto-creates PostgreSQL, but make sure `DATABASE_URL` is set in variables
- Test: Click the "PostgreSQL" plugin in Railway dashboard

**White screen on your domain**
1. Check that your DNS records are set correctly (wait 10-15 min)
2. Test with: `nslookup your-domain.com`
3. Should show your Railway IP

---

## Going Live Checklist

- [ ] Deploy on Railway.app (or Render/PythonAnywhere)
- [ ] Get live URL (e.g., `https://unlock-production.railway.app`)
- [ ] Buy domain name
- [ ] Point domain to your app (via DNS)
- [ ] Test: Open domain in browser, see homepage
- [ ] Create landing page with early access form
- [ ] Setup email notifications (SendGrid)
- [ ] Test: Submit early access form, check email
- [ ] Create Twitter/X account
- [ ] Create Gmail for support@unlock.app
- [ ] Post launch announcement

---

## Next: Get Your First Customers

Once deployed:

1. **Email 10 accountants:**
   ```
   Subject: Free compliance calendar for your SME clients
   
   Hi [Name],
   
   I built a tool that shows all Kenyan compliance deadlines in one calendar.
   PAYE, VAT, NSSF, housing levy, county permits - all with penalty amounts.
   
   Your clients can stop tracking this in spreadsheets.
   
   Demo: https://unlock.app
   
   Let me know what you think.
   
   [Your name]
   ```

2. **Post on Twitter:**
   ```
   Just launched UNLOCK: compliance calendar for Kenya SMEs.
   
   Never miss a PAYE deadline again. See all filing dates + penalties in one place.
   
   Free early access: https://unlock.app
   
   @unlock_app #Kenya #SME
   ```

3. **Join LinkedIn groups:**
   - Kenya Business Forum
   - SME Founders Kenya
   - Nairobi Entrepreneurs
   - Post: "Built a compliance calendar for SME owners - feedback welcome"

4. **WhatsApp groups:**
   - Join professional associations (accountants, business groups)
   - Share link: "Hey, built this for SME compliance tracking"

---

## You're Live! 🚀

Your app is now accessible 24/7 to customers in Kenya and beyond.

Next goal: 50 signups → 5 paying customers → KES 50K MRR → Raise seed funding.

Good luck!
