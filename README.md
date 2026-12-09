# Micro-project scoreboard

Website: https://ambit-oop-2026.github.io

* `index.html` / `scores.json` are generated – do not edit them by hand.
* `scoreboard/build_site.py` reads the latest **Autograder: x/120** status of every `Txx-Pyy` repository, the team's
  latest push time and `scoreboard/roster.csv` (team, usn, name), and writes the page from `scoreboard/template.html`.
* `.github/workflows/scoreboard.yml` runs it about every 30 minutes (Actions tab → *Update scoreboard* → *Run workflow*
  to run it now). Actions minutes are free for public repositories.
* The secret `SCOREBOARD_TOKEN` (Settings → Secrets and variables → Actions) is a classic token of the staff account with
  the `repo` scope. Renew it before it expires.

To fix a name or add a student, edit `scoreboard/roster.csv` and commit. To take the site down, delete this repository.
