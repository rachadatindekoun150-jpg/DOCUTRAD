# DOCUTRAD (Python / Flask)
## Dans Visual Studio Code
1. Fichier > Ouvrir un dossier... > sélectionnez `docutrad_py`
2. Terminal > Nouveau terminal, puis :
   - Windows : `python -m venv .venv` puis `.venv\Scripts\activate`
   - Mac/Linux : `python3 -m venv .venv` puis `source .venv/bin/activate`
3. `pip install -r requirements.txt`
4. `python app.py` puis ouvrez http://localhost:5000

## Traduction gratuite
- Par défaut : MyMemory, sans clé (~5 000 caractères/jour).
- Plus de quota : définissez MYMEMORY_EMAIL (50 000/jour), ou lancez LibreTranslate (Docker) et définissez LIBRETRANSLATE_URL.
  Ex. Windows PowerShell : `$env:LIBRETRANSLATE_URL="http://localhost:5000"` (changez le port de Flask si besoin).

## Limites
- DOCX et TXT : mise en page conservée. PDF : texte extrait puis restitué en DOCX. PDF scannés : pas d'OCR.
- Fichiers traités en mémoire uniquement (jamais écrits sur disque), 10 Mo max, 10 requêtes/10 min/IP.
