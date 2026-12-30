# Putting the website on a server

One small Ubuntu server runs everything: the website, the API and a copy of the database. Your
computer stays the place where filings are read and figures calculated. The server only shows the
result. It holds no SEC contact, no API key and none of the original filings.

## Once: create the server

On any provider with Ubuntu 24.04. The live site runs on a Google Cloud `e2-medium` (4 GB), which
shows a company page in about 1.5 seconds, and in about 6 with six visitors at the same moment:

1. Create a Linux server: Ubuntu 24.04, 2 GB of memory or more, 2 vCPUs.
2. Give it a static IP, so its address never changes.
3. In its firewall, open HTTPS (443) and HTTP (80), and allow SSH (22) from your own IP only.
4. Put your SSH key on it, for a user who may run `sudo`.

If your own IP changes, sending stops with a connection timeout until the rule for port 22 names the
new one. On Google Cloud, in Cloud Shell:

```bash
gcloud compute firewall-rules update default-allow-ssh --source-ranges=YOUR_IP/32
```

## Send the site, and send it again after any change

From the repository root, with Docker running and the real database up:

```bash
WI_SSH="ssh -i ~/.ssh/weekly-intel" deploy/send.sh ubuntu@SERVER_IP
```

It builds the images, installs Docker on a new server, copies the images, the six company reports
and the database, and starts the site. The database copy is one transaction: if it fails, the server
keeps what it had. The real database is only read.

The first run writes the address, the user name and the password to
`~/weekly-intel-data/site-login.txt`, which only you can read. The server stores a hash of the
password, not the password.

## The address

Without a domain the site is at `https://` plus the IP with dashes plus `.sslip.io`, a free service
that turns such names back into the IP. For a domain of your own, point an A record at the static IP
and give the name on the first run:

```bash
deploy/send.sh ubuntu@SERVER_IP intel.example.com
```

Later, change `WI_SITE_ADDRESS` in `/opt/weekly-intel/.env` on the server and send again. Caddy gets
and renews the HTTPS certificate by itself.

## Open it to everyone, or close it again

The site starts with a password. On the server, set `WI_SITE_ACCESS=public` (or `private`) in
`/opt/weekly-intel/.env`, then send again. Any other value stops the site instead of opening it.

## Backups

The server needs none: everything on it is a copy and can be sent again. The original is the
database on your computer; back that up as `docs/first-campaign.md` describes.

## Stop paying

Delete the server **and** its static IP. A stopped server can still cost money, and so can a static
IP that is attached to nothing.
