# Paperdex

Paperdex is a local research workspace for exploring an arXiv paper and the work around it. Search by title, keywords, or arXiv ID, then open a paper to find its code, models, related research, and public reviews in one place.

Paperdex was developed as a **university capstone design project**. It runs on your computer, and **you can start searching without an API key**.

![Paperdex home with paper search and upcoming AI conference deadlines](docs/paperdex-home.png)

## Project goal

Paperdex aims to reduce the time researchers spend switching between a paper, its repository, model pages, citation indexes, and conference records. The project tests whether using a single paper as the starting point makes it easier to move from finding a paper to reading it, checking its evidence, and following related work.

Paperdex coordinates independent research sources and shows where each result came from. It keeps paper context on the user's computer and lets users inspect available results as each source responds.

## What you can do

- **Find a paper.** Search by title, keywords, arXiv ID, or arXiv link. Keyword discovery focuses on AI, computer science, and robotics.
- **Explore connected resources.** Open repositories, project pages, Hugging Face models, datasets, and demos where available. Source labels explain how each resource was linked to the paper.
- **Follow the research.** Browse citing papers and related work, sort related papers by Recommended or Latest, and optionally use Gemini to rank indexed candidates.
- **Check publication and review evidence.** View available venue records, public OpenReview records, and verified conference media.
- **Read and organize.** Open a PDF in the workspace, save the paper to Zotero Desktop, or check upcoming AI conference deadlines in your time zone.

## Quick start on Windows

1. Install Python **3.12 or newer** and Node.js **22 or newer**, with npm available.
2. Download or clone the source and open its folder.
3. Run [`Install-Paperdex.cmd`](Install-Paperdex.cmd) once to install Python and web dependencies.
4. Run [`Start-Paperdex.cmd`](Start-Paperdex.cmd). It starts the local API and web app and opens [paperdex.localhost:5173](http://paperdex.localhost:5173).

You can also run the two launchers from PowerShell in the project folder:

```powershell
.\Install-Paperdex.cmd
.\Start-Paperdex.cmd
```

If the browser cannot resolve the local name, open [127.0.0.1:5173](http://127.0.0.1:5173). The launcher uses ports `5173` for the web app and `8000` for the API. If either port is occupied or startup fails, check the launcher message and the logs under `runtime/`.

## API keys

**Basic paper search uses public arXiv access. You can start without an API key.**
Search suggestions and citation coverage depend on the source and its request limits.
Gemini selection requires your own Google API key.

1. Click **API keys** in the toolbar.
2. Enter your own key in the field for the provider you want to use, then click **Save keys**.
3. On Windows, run [`Restart-Paperdex.cmd`](Restart-Paperdex.cmd). If you started the API manually, restart that process instead.

The settings screen shows which keys are configured without displaying their values.
Use **Remove saved key** to remove a key saved in the app. Paperdex stores these
keys in a plain-text configuration file in your OS user data folder. Keep that file
private. If you prefer file-based setup, use [`.env.example`](.env.example) as a
template for a local `.env`. Process environment variables take precedence over
keys saved in the app, which take precedence over entries in `.env`.

| Setting | What it enables |
| --- | --- |
| `OPENALEX_API_KEY` | Authenticated OpenAlex access for suggestions and scholarly metadata. |
| `SEMANTIC_SCHOLAR_API_KEY` | Authenticated Semantic Scholar lookup for citations and related work. |
| `HF_TOKEN` | Authenticated Hugging Face access. Public lookups can use anonymous access. |
| `GITHUB_TOKEN` | GitHub repository search when a linked public repository has not already been found. Public repository verification supports anonymous access. |
| `GITHUB_USERNAME` | An optional GitHub profile link in the sidebar. |
| `GEMINI_API_KEY` | The optional **Gemini selection** mode under **Papers**. |
| `GEMINI_MODEL` | An optional Gemini model override. See the default in `.env.example`. |
| `DATABASE_PATH` | An optional absolute path to the local SQLite database. |

When you choose **Gemini selection**, Paperdex sends the paper title, abstract, and indexed candidate metadata to Google. The standard paper lists use scholarly indexes. To export to Zotero, open **Zotero Desktop**, select **Save to Zotero** in Paperdex, and approve the connection in Zotero if prompted.

Public lookups depend on provider availability and rate limits. If suggestions are unavailable, press **Enter** to run the paper search. Where available, Paperdex can show saved results during a provider outage.

## Local data

Paperdex stores paper records and cached source results in SQLite on the computer running the backend. It retrieves metadata on demand. The app uses a small per-paper cache and does not require a bulk OpenAlex download.

| Operating system | Default database path |
| --- | --- |
| Windows | `%LOCALAPPDATA%/Paperdex/paperdex.sqlite3` |
| macOS | `~/Library/Application Support/Paperdex/paperdex.sqlite3` |
| Linux | `${XDG_DATA_HOME:-~/.local/share}/paperdex/paperdex.sqlite3` |

Browser preferences, such as the color theme and recent paper shortcuts, are scoped to the address you use. Both local URLs access the same backend database. Keep your `.env`, databases, logs, and local backups outside published source packages.

## How Paperdex works

```mermaid
flowchart LR
    researcher["Researcher"]
    subgraph local["Researcher's computer"]
        web["React workspace · Vite"]
        api["FastAPI · search, workspace, and source endpoints"]
        orchestration["Source orchestration and cache"]
        db[("SQLite · paper records and cached results")]
        keys["Local provider settings · optional API keys"]
        zotero["Zotero Desktop"]
    end
    subgraph external["External research sources"]
        arxiv["arXiv · search and PDF"]
        indexes["Scholarly indexes · citations and related papers"]
        sources["Code, models, conference records, and public reviews"]
        gemini["Gemini · optional candidate ranking"]
    end

    researcher --> web
    web -->|"Search, open, refresh, export"| api
    api -->|"Results and streamed source updates"| web
    api --> arxiv
    api --> orchestration
    keys --> api
    orchestration <-->|"Read and update cached results"| db
    orchestration --> indexes
    orchestration --> sources
    api -->|"Only when Gemini selection is requested"| gemini
    api -->|"Save with user approval"| zotero
```

1. Enter a title, keyword, or arXiv identifier. Paperdex resolves the query and starts a workspace for the paper you select.
2. The backend reads saved results and checks independent sources as needed. It streams updates so connected resources can appear while slower checks continue.
3. Paper records and cached results are stored in local SQLite. Gemini ranking and Zotero export run when you select those features.

## Development

Paperdex uses React and Vite for the web app, FastAPI for the API, and SQLite for local storage. The backend coordinates independent source adapters and streams results to the browser as each check finishes.

| Path | Contents |
| --- | --- |
| [`apps/web/`](apps/web/) | Research workspace and PDF reader |
| [`apps/api/`](apps/api/) | FastAPI endpoints |
| [`packages/`](packages/) | Connectors, orchestration, and storage |
| [`tests/`](tests/) | Backend tests and provider fixtures |
| [`docs/`](docs/) | README screenshot |

After installing dependencies on Windows, run the API and web server in separate terminals from the project root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.api.app:app --reload --host 127.0.0.1 --port 8000
```

```powershell
npm.cmd --prefix apps/web run dev -- --port 5173
```

Run the local checks:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/unit
.\.venv\Scripts\python.exe -m unittest discover -s tests/contract
npm.cmd --prefix apps/web test
npm.cmd --prefix apps/web run build
```

The optional live conference evaluation uses external `seed_<year>.jsonl` files for sampling. Set `PAPERDEX_SEED_DIR` to the folder containing those files when running that evaluation. They are separate from the app's installation.

## Scope and license

Paperdex currently targets local, single-user research. Source coverage varies by paper, and private or unpublished review records may be unavailable. A shared deployment would need its own authentication and per-user data isolation.

Paperdex source code is released under the [MIT License](LICENSE). Third-party
software and service content follow their respective terms.
