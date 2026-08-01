# UNLOCK Deployment Guide

## Quick Start (Development)

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # or .venv\Scripts\activate on Windows
pip install flask werkzeug requests
python app.py
```

Navigate to `http://localhost:8000`

---

## Production Deployment (Recommended: DigitalOcean or AWS)

### Step 1: Set up Server

**DigitalOcean Droplet (USD $6/month)**
- Ubuntu 22.04, 1GB RAM, 25GB SSD
- SSH access configured

**Install dependencies:**
```bash
sudo apt update && sudo apt install -y python3.11 python3-pip python3-venv postgresql
```

### Step 2: Clone Repository

```bash
git clone <your-repo> /home/unlock/app
cd /home/unlock/app/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install gunicorn
```

### Step 3: Setup PostgreSQL Database

```bash
sudo -u postgres psql

# In psql:
CREATE DATABASE unlock_prod;
CREATE USER unlock_user WITH PASSWORD 'your_secure_password';
GRANT ALL PRIVILEGES ON DATABASE unlock_prod TO unlock_user;
ALTER DATABASE unlock_prod OWNER TO unlock_user;
\q
```

### Step 4: Environment Variables

Create `.env` file:
```bash
cat > /home/unlock/app/backend/.env << 'EOF'
DATABASE_URL=postgresql://unlock_user:your_secure_password@localhost:5432/unlock_prod
UNLOCK_DB_PATH=/var/lib/unlock/unlock.db  # if using SQLite
FLASK_ENV=production
SECRET_KEY=$(openssl rand -hex 32)
ANTHROPIC_API_KEY=your_key_here_if_using_claude
EOF

chmod 600 /home/unlock/app/backend/.env
```

### Step 5: Update app.py for Production

Replace hardcoded path:
```python
# Instead of:
# DB_PATH = os.path.join(_HERE, "unlock.db")

# Use:
DB_PATH = os.environ.get("UNLOCK_DB_PATH", os.path.join(_HERE, "unlock.db"))
```

### Step 6: Create Systemd Service

Create `/etc/systemd/system/unlock.service`:
```ini
[Unit]
Description=UNLOCK Compliance Calendar API
After=network.target postgresql.service

[Service]
Type=notify
User=unlock
WorkingDirectory=/home/unlock/app/backend
Environment="PATH=/home/unlock/app/backend/.venv/bin"
Environment="DATABASE_URL=postgresql://unlock_user:password@localhost:5432/unlock_prod"
ExecStart=/home/unlock/app/backend/.venv/bin/gunicorn \
    --workers 4 \
    --bind 0.0.0.0:8000 \
    --timeout 30 \
    --access-logfile - \
    --error-logfile - \
    app:app

Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

### Step 7: Start Service

```bash
sudo systemctl daemon-reload
sudo systemctl enable unlock
sudo systemctl start unlock
sudo systemctl status unlock
```

### Step 8: Setup Nginx Reverse Proxy

Install Nginx:
```bash
sudo apt install -y nginx
```

Create `/etc/nginx/sites-available/unlock`:
```nginx
server {
    listen 80;
    server_name unlock.app;  # Replace with your domain
    
    # Redirect HTTP to HTTPS
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl http2;
    server_name unlock.app;
    
    # SSL certificates (use Let's Encrypt)
    ssl_certificate /etc/letsencrypt/live/unlock.app/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/unlock.app/privkey.pem;
    
    # Security headers
    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header X-Frame-Options "DENY" always;
    add_header X-Content-Type-Options "nosniff" always;
    
    # Proxy to Gunicorn
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 30s;
    }
}
```

Enable site:
```bash
sudo ln -s /etc/nginx/sites-available/unlock /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl restart nginx
```

### Step 9: Setup SSL with Let's Encrypt

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot certonly --nginx -d unlock.app
```

### Step 10: Database Backups

Create backup script `/usr/local/bin/backup-unlock.sh`:
```bash
#!/bin/bash
BACKUP_DIR="/backups/unlock"
mkdir -p $BACKUP_DIR
pg_dump -U unlock_user -h localhost unlock_prod | gzip > $BACKUP_DIR/unlock_$(date +%Y%m%d_%H%M%S).sql.gz

# Keep last 30 days
find $BACKUP_DIR -name "*.sql.gz" -mtime +30 -delete
```

Make executable and add to crontab:
```bash
chmod +x /usr/local/bin/backup-unlock.sh
echo "0 2 * * * /usr/local/bin/backup-unlock.sh" | sudo crontab -
```

### Step 11: Monitoring

**Setup Sentry for error logging:**
```python
# In app.py, after Flask init:
import sentry_sdk
from sentry_sdk.integrations.flask import FlaskIntegration

sentry_sdk.init(
    dsn="your_sentry_dsn",
    integrations=[FlaskIntegration()],
    traces_sample_rate=0.1
)
```

**Setup Uptime Monitoring:**
- Use UptimeRobot (free tier) for basic monitoring
- Point to: `https://unlock.app/health`

---

## Database Migration (SQLite → PostgreSQL)

If you need to migrate from SQLite to PostgreSQL:

```python
# migration.py
import sqlite3
import psycopg2
import json

sqlite_conn = sqlite3.connect('unlock.db')
pg_conn = psycopg2.connect(os.environ['DATABASE_URL'])

# Copy tables
for table in ['organizations', 'users', 'memberships', 'business_profiles', 'obligation_instances']:
    sqlite_cursor = sqlite_conn.cursor()
    sqlite_cursor.execute(f"SELECT * FROM {table}")
    rows = sqlite_cursor.fetchall()
    
    for row in rows:
        # Insert into PostgreSQL
        # (Implement based on schema)
```

---

## Monitoring Checklist

Daily:
- [ ] Service status: `systemctl status unlock`
- [ ] Disk space: `df -h`
- [ ] Database: `du -sh /var/lib/postgresql`

Weekly:
- [ ] Error logs: Check Sentry
- [ ] Uptime: Check UptimeRobot
- [ ] Backup integrity: Test restore

Monthly:
- [ ] SSL certificate expiry: `certbot renew --dry-run`
- [ ] Database VACUUM: `sudo -u postgres vacuumdb unlock_prod`
- [ ] Performance: Check slow query logs

---

## Troubleshooting

**Service won't start:**
```bash
sudo journalctl -u unlock -n 50 --no-pager
```

**Database connection error:**
```bash
psql -U unlock_user -h localhost -d unlock_prod
```

**High memory usage:**
```bash
# Reduce Gunicorn workers
# Edit /etc/systemd/system/unlock.service
# Change --workers 4 to --workers 2
sudo systemctl restart unlock
```

**SSL certificate renewal:**
```bash
sudo certbot renew
```

---

## Costs (Monthly)

| Service | Cost | Notes |
|---------|------|-------|
| DigitalOcean Droplet | $6 | 1GB RAM, 25GB SSD |
| Database backups | $5 | S3/DO Spaces |
| Monitoring (Sentry) | $0 | Free tier |
| Domain | $10 | Your domain registrar |
| SSL Certificate | $0 | Let's Encrypt (free) |
| **Total** | ~$21/month | Scales to ~$50/month at 1000 users |

---

## Scaling (When You Hit Limits)

At 1,000+ users:
1. Add database read replicas
2. Add Redis cache for rate limiting
3. Use CDN for static assets
4. Scale Gunicorn to 8-16 workers
5. Consider load balancer (HAProxy or AWS ALB)

---

## Production Checklist

Before going live:

- [ ] SSL certificate installed and renewing automatically
- [ ] Database backups working (test restore)
- [ ] Monitoring enabled (Sentry, UptimeRobot)
- [ ] Environment variables secured (.env not in git)
- [ ] Rate limiting enabled
- [ ] CORS headers set correctly
- [ ] Secrets rotated
- [ ] Logging configured
- [ ] Error pages customized
- [ ] Security headers set (HSTS, X-Frame-Options, etc.)
- [ ] Database performance tuned (indexes)
- [ ] Load testing completed
- [ ] Incident response plan documented
- [ ] On-call rotation configured

---

## Launch Verification

```bash
# Test health endpoint
curl https://unlock.app/health

# Test API with auth
curl -H "X-User-Id: test" -H "X-Org-Id: test" https://unlock.app/profile

# Check SSL certificate
openssl s_client -connect unlock.app:443
```

You're ready to launch! 🚀

