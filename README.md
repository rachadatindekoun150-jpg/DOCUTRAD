# DOCUTRAD (Python / Flask) — version multi-moteurs

## Principe
Le site peut utiliser plusieurs traducteurs. Ils sont essayés dans l'ordre (variable `ENGINES_ORDER`) :
si l'un échoue (quota atteint, panne, langue non gérée), le suivant prend automatiquement le relais.
Un moteur en quota est mis en pause 30 min, un moteur en panne 1 min.
Seuls les moteurs configurés sont actifs. MyMemory est toujours disponible en dernier recours.
Si au moins 2 moteurs sont actifs, une liste « Moteur de traduction » apparaît : le visiteur peut
choisir son moteur préféré (les autres restent en secours).

## Variables d'environnement
| Variable | Rôle |
|---|---|
| `DEEPL_API_KEY` | Active DeepL (clé gratuite finissant par `:fx`) |
| `LIBRETRANSLATE_URL` / `LIBRETRANSLATE_KEY` | Active LibreTranslate |
| `GOOGLE_API_KEY` | Active Google Cloud Translation |
| `MYMEMORY_EMAIL` | Passe MyMemory à 50 000 caractères/jour |
| `ENGINES_ORDER` | Ordre d'essai, ex. `deepl,libretranslate,mymemory` |

## En local (Visual Studio Code)
1. Fichier > Ouvrir un dossier... > `docutrad_py`
2. Terminal : `python -m venv .venv` puis `.venv\Scripts\activate` (Windows) ou `source .venv/bin/activate`
3. `pip install -r requirements.txt`
4. PowerShell, par exemple : `$env:DEEPL_API_KEY="votre_cle"` puis `$env:MYMEMORY_EMAIL="vous@mail.com"`
5. `python app.py` puis ouvrez http://localhost:5000

## Sur Render
- Build Command : `pip install -r requirements.txt`
- Start Command : `gunicorn app:app --workers 1 --threads 8 --timeout 300`
- Onglet **Environment** : ajoutez les variables ci-dessus (jamais les clés dans le code).
- Health Check Path (optionnel) : `/health`

## Limites
- DOCX et TXT : mise en page conservée. PDF : texte extrait puis restitué en DOCX. PDF scannés : pas d'OCR.
- Fichiers traités en mémoire uniquement, 10 Mo max, 10 requêtes/10 min/IP.
- Les quotas des services gratuits restent limités : prévoyez 2 moteurs ou plus.
