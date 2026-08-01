# Deploy UNLOCK Right Now (30 Minutes)

## Step 1: Create GitHub Account & Push Code (5 min)

1. Go to [github.com](https://github.com) and sign up (free)
2. Open PowerShell on your Windows machine:

```powershell
cd "C:\Users\Mwanja\Downloads\unlock-app"
git init
git add .
git commit -m "Initial UNLOCK release"
git branch -M main
```

3. Create a new repository on GitHub.com (click + icon, "New repository")
   - Name it: `unlock`
   - Click "Create repository"

4. Copy the commands GitHub shows you and paste in PowerShell:

```powershell
git remote add origin https://github.com/YOUR_USERNAME/unlock.git
git push -u origin main
```

(Replace `YOUR_USERNAME` with your actual GitHub username)

## Step 2: Deploy on Railway.app (5 min)

1. Go to [railway.app](https://railway.app)
2. Click "Sign in with GitHub"
3. Authorize Railway to access GitHub
4. Click "New Project" 
5. Select "Deploy from GitHub repo"
6. Find and click "unlock" repository
7. When asked "Which directory should we deploy from?" → type: `backend`
8. Click "Deploy"

**Railway will automatically:**
- Download your code
- Install dependencies from `requirements.txt`
- Create a PostgreSQL database
- Start your app with Gunicorn
- Give you a live URL (e.g., `https://unlock-production.railway.app`)

**Wait 2-3 minutes for it to deploy.** You'll see a ✓ checkmark when done.

## Step 3: Test Your Live App (2 min)

1. Click the URL that Railway gives you
2. You should see the UNLOCK homepage
3. **You're live!** 🎉

## Step 4: Get a Custom Domain (5 min)

1. Buy a domain:
   - [Namecheap](https://www.namecheap.com) ($2/year)
   - [GoDaddy](https://www.godaddy.com) ($10/year)
   - [Google Domains](https://domains.google.com) ($12/year)

2. In Railway dashboard:
   - Click your project
   - Go to "Settings" → "Domain"
   - Click "Add Domain"
   - Enter your domain (e.g., `unlock.app`)

3. Copy the DNS records Railway shows
4. Go to your domain registrar's settings
5. Paste the DNS records into "Custom DNS"
6. Wait 10-15 minutes for DNS to propagate

Now you can access your app at `https://unlock.app`

## Step 5: Start Getting Customers (Ongoing)

### Email Accountants (Right Now)

Send emails to 10 accounting firms:

```
Subject: Free compliance calendar for your SME clients

Hi [Name],

I just launched UNLOCK - a compliance calendar for Kenyan businesses.

Shows all filing deadlines:
- PAYE (due 9th)
- VAT (due 20th)
- NSSF, SHIF, housing levy, county permits
- Plus exact penalty amounts

Your clients can stop tracking this in spreadsheets.

Try it free: https://unlock.app

Let me know what you think.

[Your Name]
Phone: [Your Phone]
```

### Share on Twitter/X

```
Just launched UNLOCK: compliance calendar for Kenya SMEs 🚀

Never miss a PAYE deadline again.
See all filing dates + penalties in one place.

Free for early users: https://unlock.app

#Kenya #SME #Startup
```

### Post in LinkedIn Groups

Join these groups and post:
- Kenya Business Forum
- SME Founders Kenya
- Nairobi Entrepreneurs

Post: "Built a compliance calendar tool for SME owners - would love feedback from Nairobi businesses"

### Share in WhatsApp Groups

Find professional WhatsApp groups (accountants, business owners, etc.) and share:
"Compliance calendar for Kenya SMEs - I built this for founders. Try free: https://unlock.app"

## You're Done! 🚀

Your app is now:
- ✅ Live on the internet 24/7
- ✅ Running on Railway's servers (not your laptop)
- ✅ Connected to a real PostgreSQL database
- ✅ Accessible from any device in the world
- ✅ Ready for customers

## Next: Track Early Access Signups

Update `app.py` to capture emails (optional):

Add this before the `if __name__ == "__main__"` line:

```python
early_access_emails = []

@app.post("/api/early-access")
def capture_early_access():
    body = request.get_json() or {}
    email = body.get("email", "").strip()
    if not email or "@" not in email:
        return {"error": "Invalid email"}, 400
    
    # Save to a file or database
    with open("early_access.txt", "a") as f:
        f.write(email + "\n")
    
    return {"success": True, "message": "Thanks for joining!"}
```

## Troubleshooting

**"Application Error" on Railway**
- Go to Railway dashboard → Logs tab
- Scroll to see error messages
- Most common: missing `requirements.txt` or `Procfile`
  - Solution: Commit and push the files, then restart deployment

**App doesn't load**
- Wait 2-3 more minutes (deployment takes time)
- Refresh your browser
- Check Railway logs for errors

**Database not connecting**
- Railway auto-creates PostgreSQL
- Check that environment variables are set
- Go to Railway project → Variables tab
- You should see `DATABASE_URL` automatically

**DNS not propagating**
- Wait 15 minutes minimum
- Test with: `nslookup your-domain.com`
- Try from different WiFi network

## Monthly Costs

- **Railway:** $5-15/month (as you grow)
- **Domain:** $2-12/year
- **Email service:** Free (SendGrid free tier)

**Total: Less than $20/month to start**

---

## You're live. Now go get customers.

The product works. The tech is there. The only thing left is to tell people about it.

10 accountant emails sent today = 3 demo calls = 1 paying customer = KES 10,000/month = You're running a software business.

Go. 🚀

