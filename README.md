# DocBot

Lokalna wyszukiwarka plików dla Windows (PySide6), wywoływana skrótem **F6**.

## Funkcje

- Skanowanie nazw plików i folderów na wszystkich lokalnych dyskach (indeks cache 6 h).
- Wyszukiwanie AI: lokalny model GGUF (`D:\models\Qwen2.5-Coder-14B-Instruct-abliterated-Q4_K_M.gguf`) uruchamiany w tle przez `llama-server` (llama.cpp, Vulkan/CUDA), z fallbackiem na API Inferway (`.env`).
- Przeszukiwanie zawartości lokalnych plików (PDF, DOCX, tekst) równolegle w wątkach — zawartość nie opuszcza komputera.
- Okno bez ramki z zaokrąglonymi rogami, animacja wjazdu po F6, `Esc` chowa okno do tła.
- Przycisk „Uruchamiaj przy starcie” (wpis w `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, haczyk ✓ po włączeniu).

## Pobranie gotowego EXE

Najnowszy `WyszukiwarkaPlikow.exe` jest w zakładce **Releases**: https://github.com/fszyszkv/docbot/releases/latest

1. Pobierz `WyszukiwarkaPlikow.exe` i wrzuć go do dowolnego folderu.
2. W tym samym folderze utwórz plik `.env` (exe czyta z niego klucz i model — nie ma ich w środku):

   ```env
   INFERWAY_API_KEY=inferway_live_...
   INFERWAY_MODEL=qwen/qwen4-35b-a3b-uncensored
   ```

3. Uruchom exe. Bez lokalnego modelu AI korzysta z API Inferway; z modelem GGUF (ścieżka `LOCAL_MODEL_PATH` w `.env`) działa lokalnie i szybciej.

## Uruchomienie

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

## Budowanie EXE (na dysku D)

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

Wynik: `dist\WyszukiwarkaPlikow.exe` (PyInstaller onefile; tymczasowe rozpakowanie i build idą na D, nie na C:).

## Konfiguracja

Plik `.env` (nie jest commitowany) obok `main.py` / exe:

```env
INFERWAY_API_KEY=inferway_live_...
INFERWAY_MODEL=qwen/qwen4-35b-a3b-uncensored
```

Opcjonalnie `LOCAL_MODEL_PATH` i `LOCAL_MODEL_PORT` (domyślnie port 8099).

## Bezpieczeństwo

- `.env` z kluczem API jest w `.gitignore` — nigdy nie trafia do repozytorium.
- Lokalny model działa w całości na tym komputerze; do API wysyłane jest tylko zapytanie i słowa kluczowe, gdy lokalny model jest niedostępny.
