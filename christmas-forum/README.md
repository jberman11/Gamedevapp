# 🎄 Family Christmas Forum

A tiny family site: profiles (no email/password), a Food board, an Activities board,
and a 7-person Secret Santa (moma, dute, phat, g, Val, JUDY!!, Emma).

## Run it
1. Install Python 3 (python.org). Nothing else is needed from pip.
2. Install `cloudflared` for the public link:
   - Mac: `brew install cloudflared`
   - Windows: `winget install --id Cloudflare.cloudflared`
3. Start the site: double-click `start.bat` (Windows) or `start.command` (Mac), or run `python server.py`.
4. Wait for the line **"Share this link with the family"** and text that `https://….trycloudflare.com`
   link to everyone. The link also gets saved to `public_link.txt`.

The link changes each time you restart. Keep the window open while people use the site, and keep your computer awake.

## Your data
- Everything lives in **`christmas_forum_data.json` on your Desktop**. It's rewritten after every save,
  and it's read back in when the server starts.
- The previous version is kept as `christmas_forum_data.json.bak` in case anything goes wrong.

## Options
```
python server.py --no-tunnel       # only people on your home Wi-Fi: http://<your-computer-ip>:8765
python server.py --port 9000
python server.py --reset-santa     # undo the Secret Santa draw (keeps names and wishes)
python server.py --data PATH.json  # use a different data file
```

## How it works for family
- On first visit they pick a name and emoji. Their phone remembers them.
  On a new device, the profile screen lists everyone, so they tap their own name to log back in.
- Secret Santa: tap **"This is me"** on your name, then write your wish. Once all 7 are claimed,
  anyone can press **Draw names**. Each person only sees who *they* got (behind a "tap to reveal").
- People can delete their own posts and comments.
