# ContaCMI OAuth Proxy

Un proxy mic, stateless, in Python/Flask care primeste callback-ul OAuth2 de la
ANAF si il pune intr-o coada efemera de unde aplicatia desktop **ContaCMI** il
poate ridica prin polling. Este proiectat sa ruleze pe contul gratuit
PythonAnywhere (utilizator `fabio2006`).

---

## 1. Ce face acest proxy

Cand un utilizator autorizeaza ContaCMI in portalul ANAF, ANAF redirectioneaza
browser-ul catre un URL HTTPS public, trimitand parametrii `code` si `state`.
Aplicatia desktop nu poate primi direct acest redirect (vezi sectiunea 2), asa
ca proxy-ul nostru intercepteaza callback-ul, salveaza `code` indexat dupa
`state` in SQLite si afiseaza utilizatorului o pagina de confirmare in romana.
Aplicatia desktop, care a generat `state` la inceput, face polling pe
`/poll?state=<UUID>` pana primeste codul, dupa care il schimba direct cu ANAF
(server-to-server) pe tokenul real.

```
+----------------+   1. Authorize         +-------------------+
|   Browser      | --------------------->  |  ANAF Login       |
| (user PC)      |                        |  (logincert.anaf) |
+----------------+                        +-------------------+
        |                                          |
        |  2. Redirect cu ?code=...&state=...      |
        |<-----------------------------------------+
        |
        v
+-----------------------------+   3. INSERT (state, code)
| https://fabio2006.python    | -----------------------------> SQLite
| anywhere.com/anaf/callback  |                                (auth_codes)
+-----------------------------+
                                          ^
                                          |
                                          | 4. GET /poll?state=<UUID>
                                          |    (la cateva secunde)
+-----------------------------+            |
| Aplicatia ContaCMI desktop  | -----------+
| (pe PC-ul utilizatorului)   |
+-----------------------------+
        |
        |  5. POST direct la ANAF cu code + client_secret
        v
+-----------------------------+
| ANAF /token                 | -> access_token + refresh_token
+-----------------------------+
```

> **Important:** proxy-ul NU vede niciodata `client_secret`-ul ANAF. Acel
> secret ramane in aplicatia desktop, iar schimbul `code -> token` se face
> direct intre PC-ul utilizatorului si serverele ANAF.

---

## 2. De ce avem nevoie de el

ANAF cere un URL HTTPS public si fix in portalul Developer pentru fiecare
aplicatie. Aplicatia ContaCMI ruleaza local pe PC-ul fiecarui client. In
practica:

- majoritatea utilizatorilor sunt in **CGNAT** (n-au IP public),
- nu vrem sa cerem domeniu/certificat HTTPS pentru fiecare instalare,
- un `localhost` HTTP nu poate fi inregistrat la ANAF.

Solutia este sa avem un singur URL public (`fabio2006.pythonanywhere.com`)
inregistrat odata la ANAF, iar acel URL doar transmite (`relay`) `code`-ul mai
departe catre instanta locala prin polling. Codul ANAF e valabil cateva minute,
asa ca polling-ul este rapid si fluxul de autentificare se incheie inainte ca
ANAF sa expire codul.

---

## 3. Cerinte

- Cont gratuit PythonAnywhere: <https://www.pythonanywhere.com/registration/register/beginner/>
- Repo-ul `ContaCMI` clonat local (vom commit-ui directorul `oauth-proxy/`).
- Acces la portalul ANAF Developer: <https://logincert.anaf.ro/>

---

## Pasul 1: pregateste fisierul `.env`

Pe masina ta locala, intra in directorul `oauth-proxy/` si copiaza fisierul
exemplu:

```bash
cd oauth-proxy
cp .env.example .env
```

Genereaza parola admin si secretul Flask cu comenzile:

```bash
python -c "import secrets; print(secrets.token_urlsafe(24))"   # pentru ADMIN_PASS
python -c "import secrets; print(secrets.token_urlsafe(32))"   # pentru FLASK_SECRET_KEY
```

Editeaza `.env` si completeaza valorile:

```ini
ADMIN_USER=admin
ADMIN_PASS=<output-ul primei comenzi>
FLASK_SECRET_KEY=<output-ul celei de-a doua>
CODE_TTL_SECONDS=300
DB_PATH=instance/proxy.db
PROXY_TRUST=1
```

> `.env` este in `.gitignore` si nu trebuie commit-uit niciodata.

---

## Pasul 2: upload pe PythonAnywhere

### Optiunea A (recomandata): prin Git

1. Pe PythonAnywhere, deschide **Bash console** din tab-ul *Consoles*.
2. Cloneaza repo-ul:

   ```bash
   cd ~
   git clone https://github.com/<user>/ContaCMI.git oauth-proxy
   ```

   Daca repo-ul este privat, foloseste un Personal Access Token sau o deploy
   key SSH (`ssh-keygen -t ed25519`, adauga cheia publica in GitHub).

3. Verifica:

   ```bash
   ls ~/oauth-proxy/oauth-proxy
   ```

   Trebuie sa vezi `app.py`, `wsgi.py`, `schema.sql`, `templates/`, `static/`.

4. Creaza `.env` direct pe server:

   ```bash
   cd ~/oauth-proxy/oauth-proxy
   nano .env
   ```

   Lipeste continutul de la *Pasul 1*. Salveaza cu `Ctrl+O`, `Enter`, `Ctrl+X`.

### Optiunea B: prin Files tab

1. Pe masina ta locala fa o arhiva ZIP: `oauth-proxy.zip` cu tot continutul
   directorului `oauth-proxy/` (NU si `.venv/`, NU si `instance/`).
2. In tab-ul *Files* al PythonAnywhere, urca `oauth-proxy.zip` in
   `/home/fabio2006/`.
3. In *Bash console*:

   ```bash
   cd ~
   mkdir -p oauth-proxy
   unzip oauth-proxy.zip -d oauth-proxy/
   ```

4. Creaza `.env` cu `nano` ca la Optiunea A.

---

## Pasul 3: creare virtualenv

In Bash console pe PythonAnywhere:

```bash
mkvirtualenv --python=python3.11 oauth-proxy
pip install -r ~/oauth-proxy/oauth-proxy/requirements.txt
```

Verifica:

```bash
pip list
```

Trebuie sa apara `flask`, `werkzeug`, `python-dotenv`.

---

## Pasul 4: configurare Web app

1. Tab **Web** -> *Add a new web app* -> *Next* -> alege **Manual
   configuration** (NU "Flask quickstart", avem nevoie sa controlam noi
   WSGI-ul) -> *Python 3.11*.
2. Dupa creare, completeaza in sectiunea *Code*:
   - **Source code:** `/home/fabio2006/oauth-proxy/oauth-proxy`
   - **Working directory:** `/home/fabio2006/oauth-proxy/oauth-proxy`
3. **WSGI configuration file:** click pe linkul afisat (ceva de genul
   `/var/www/fabio2006_pythonanywhere_com_wsgi.py`), sterge tot continutul si
   pune in loc:

   ```python
   import sys

   path = "/home/fabio2006/oauth-proxy/oauth-proxy"
   if path not in sys.path:
       sys.path.insert(0, path)

   from wsgi import application  # noqa: F401
   ```

4. **Virtualenv:** `/home/fabio2006/.virtualenvs/oauth-proxy`
5. **Static files:** adauga o intrare:
   - URL: `/static/`
   - Directory: `/home/fabio2006/oauth-proxy/oauth-proxy/static/`
6. **Environment variables:** pe contul Free **nu se pot seta** variabile din
   UI. Folosim `python-dotenv` (deja in `requirements.txt`) — `app.py`
   incarca automat `.env` din directorul `oauth-proxy/oauth-proxy/`.
   Asigura-te ca `.env` exista in acel director (vezi Pasul 1/2).

   > **Alternativa daca preferi:** poti hardcoda variabilele direct in WSGI
   > file (in zona Web tab), inainte de `from wsgi import application`:
   >
   > ```python
   > import os
   > os.environ["ADMIN_USER"] = "admin"
   > os.environ["ADMIN_PASS"] = "<parola lunga>"
   > os.environ["FLASK_SECRET_KEY"] = "<secret>"
   > os.environ["PROXY_TRUST"] = "1"
   > ```
   >
   > Recomandam totusi `.env` + dotenv ca sa nu pui parole intr-un fisier
   > deschis de UI-ul PythonAnywhere.

---

## Pasul 5: reload web app

Apasa butonul mare verde **Reload fabio2006.pythonanywhere.com** din tab-ul
*Web*.

Apoi deschide in browser:

<https://fabio2006.pythonanywhere.com/healthz>

Trebuie sa primesti un raspuns JSON de tip:

```json
{"status":"ok","time":"2026-05-31T14:00:00+00:00"}
```

Daca primesti 502/500: deschide *Web tab -> Log files -> Error log* si
verifica ultimele linii.

---

## Pasul 6: configurare portal ANAF Developer

1. Login pe <https://logincert.anaf.ro/> cu certificatul calificat.
2. Intra in sectiunea *OAuth / Aplicatii* si creaza o aplicatie noua (sau
   editeaza una existenta).
3. La **Callback URL 1** (Redirect URI) pune **exact** sirul:

   ```
   https://fabio2006.pythonanywhere.com/anaf/callback
   ```

   Fara trailing slash. Trebuie sa fie identic, caracter cu caracter, cu ce
   trimite aplicatia ContaCMI in parametrul `redirect_uri`.

4. Salveaza. ANAF iti va da `client_id` si `client_secret`. Pastreaza-le in
   safe — vor merge in configuratia ContaCMI desktop, NU pe acest proxy.

---

## Pasul 7: configurare ContaCMI desktop (TODO)

> **Acest pas va fi acoperit intr-o iteratie separata.**
>
> Va trebui sa modificam aplicatia ContaCMI pentru a:
>
> - genera `state` ca UUID,
> - face polling la `https://fabio2006.pythonanywhere.com/poll?state=<UUID>`
>   in loc sa asculte un callback local,
> - salveaza in config-ul aplicatiei:
>   `CONTACMI_OAUTH_PROXY_URL=https://fabio2006.pythonanywhere.com`.

---

## Operare

- **Dashboard admin:** <https://fabio2006.pythonanywhere.com/admin>
  (cere `ADMIN_USER` / `ADMIN_PASS` prin Basic Auth).
- **Curatare manuala expirate:** butonul *Sterge codurile expirate* din
  dashboard.
- **Sterge tot istoricul:** butonul rosu *Sterge tot istoricul* (cere
  confirmare JS).
- **Log-uri:** PythonAnywhere -> tab *Web* -> *Log files* -> *Error log* si
  *Server log*. Toate INFO-urile aplicatiei sunt scrise pe stdout, deci ajung
  in *Server log*.

---

## Limite Free Tier

- **CPU:** 100s/zi. Un request al proxy-ului ia ~0.1s, deci poti suporta
  cateva mii de callback-uri zilnic — mult peste cat ai nevoie pentru ANAF.
- **Inactivitate:** dupa 3 luni fara activitate sau fara re-login pe PA,
  web app-ul se "dezactiveaza" — il reactivezi cu un login + Reload.
- Doar **1 web app** in cont Free.
- **Fara custom domain** pe Free; URL-ul ramane `fabio2006.pythonanywhere.com`.
- Daca vrei un domeniu custom (de ex. `proxy.cmivintila.ro`), e nevoie de
  planul Hacker $5/luna — instrucțiunile pentru asta vor fi adaugate intr-o
  iteratie separata.

---

## Securitate

- Schimba `ADMIN_PASS` la o parola lunga unica (24+ caractere). Foloseste
  `python -c "import secrets; print(secrets.token_urlsafe(24))"`.
- `FLASK_SECRET_KEY` trebuie sa fie random (32+ caractere). Acelasi mod de
  generare.
- Codul ANAF e valabil **5 minute** (`CODE_TTL_SECONDS=300`), dupa care e
  sters automat sau de butonul "Sterge expirate".
- Proxy-ul **nu salveaza tokenuri** — acelea ajung direct la ContaCMI desktop,
  prin schimbul server-to-server cu ANAF.
- Proxy-ul **nu vede niciodata** `client_secret`-ul ANAF.
- Toate query-urile SQL folosesc parametri legati (`?`), deci nu exista
  SQL injection.
- HTTP Basic Auth pentru `/admin` foloseste comparare in timp constant
  (`werkzeug.security.compare_digest`).
- Formularele admin au token CSRF per-sesiune.

---

## Troubleshooting

| Simptom | Cauza probabila | Solutie |
|---|---|---|
| `/healthz` da **500** | exceptie la import sau la initializarea DB | *Web tab -> Log files -> Error log*; cel mai probabil `.env` lipseste sau `DB_PATH` indica un loc nescriptibil |
| `/anaf/callback` da **404** | Source code path gresit in *Web tab* | Verifica `/home/fabio2006/oauth-proxy/oauth-proxy` (de doua ori `oauth-proxy` — directorul de repo + sub-directorul de proxy) |
| ANAF spune **redirect_uri mismatch** | URL-ul difera de cel din portal | Trebuie identic, inclusiv schema (`https://`), domeniu, path, fara trailing slash |
| `/admin` da **401** infinit | Browser nu trimite Basic Auth | Logout din browser sau foloseste tab Incognito; verifica `ADMIN_USER`/`ADMIN_PASS` in `.env` |
| Dashboard arata "Niciun callback" desi am facut autorizare | Crash silent la INSERT | Verifica *Server log* sau ruleaza local `python app.py` si fa un request de test |

---

## Update viitoare

```bash
cd ~/oauth-proxy
git pull
```

Apoi *Web tab -> Reload fabio2006.pythonanywhere.com*.

Daca s-au schimbat dependentele:

```bash
workon oauth-proxy
pip install -r ~/oauth-proxy/oauth-proxy/requirements.txt
```

---

## Dezvoltare locala

```bash
cd oauth-proxy
python -m venv .venv
.venv\Scripts\Activate.ps1            # PowerShell pe Windows
# sau: source .venv/bin/activate      # Linux/macOS

pip install -r requirements.txt
pip install pytest

# rulare suite teste
pytest -v

# rulare server local de dev (pe :5050)
python app.py
```

URL-ul ANAF de testat in dev: `http://127.0.0.1:5050/anaf/callback?state=<UUID>&code=test`

---

## URL de paste in portalul ANAF Developer

```
https://fabio2006.pythonanywhere.com/anaf/callback
```
