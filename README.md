# Cart Builder

Drag-and-drop web app for building Membot brain cartridges from documents.

## Quick Start

```bash
cd cart-builder
pip install flask pymupdf python-docx openpyxl striprtf sentence-transformers
python app.py
```

Open http://localhost:5000

## What It Does

1. **Browse** existing carts via the My Carts panel with breadcrumb navigation
2. **Upload** documents (PDF, DOCX, XLSX, TXT, MD, RTF) via drag-and-drop or file browser
3. **Preview** extracted text and edit metadata (owner, description, tags) per file
4. **Build** a brain cartridge — embeds with Nomic, generates sign-zero signatures, creates Pattern 0 manifest with per-pattern metadata, packages as `.cart.npz`
5. **Search** the built cart right in the browser
6. **Deploy** the cart to a remote Membot server

## Cart Status

The status bar at the top always shows your current state:
- **No cart loaded** — browse carts or drop files to start
- **New cart — N files ready** — files uploaded, ready to build
- **Editing: cart-name** — working with an existing cart

## Metadata

Click the **Metadata** button on any file card to set owner, description, and tags. Metadata is:
- Displayed in the Pattern 0 manifest
- Saved per-pattern in the built cart (owner, description, tags per chunk)
- Persisted to a `.meta.json` sidecar file (survives close/reopen)
- Carried over when replacing a file

## Editing Existing Carts

Click **Open** on any cart in the My Carts panel. The cart's contents load as file cards with their saved metadata. From there:

- **Add** more files via drag-and-drop
- **Remove** a file (click the red X) — soft-removes with undo
- **Replace** a file — swaps the document but preserves metadata
- Click **Update Cart** to rebuild with your changes

Updated carts are saved back to their original directory, not the default `built_carts/` folder.

Large carts (100+ source files) are capped to prevent browser overload. The cart is still fully searchable even when file cards are truncated.

**Note:** Changes are NOT saved until you click Build/Update Cart.

## Pattern 0

Every built cart includes a Pattern 0 manifest containing:
- Cart name, creator, creation timestamp
- File count and total chunks
- Per-file metadata (name, owner, description, tags, chunk count)
- Embedding model and dimension

Pattern 0 is the cart's self-describing header — any agent mounting the cart can read it to understand what's inside.

## Deploying

The Deploy button uploads the built cart to a remote Membot server. Default target is `137.184.227.79:8040` (writable endpoint with Bearer auth).

## File Structure

```
cart-builder/
  app.py              Flask backend
  parsers.py          Document text extraction (PDF, DOCX, XLSX, TXT, MD, RTF)
  builder.py          Embedding + sign-zero + Pattern 0 + per-pattern metadata
  cartridge_builder.py  Membot cartridge builder (imported from membot repo)
  templates/
    index.html        Single-page app
  static/
    style.css         Dark mode UI
    app.js            Frontend logic
  uploads/            Temp storage for uploaded files
  built_carts/        Default output directory for new carts
```

## Dependencies

- Flask
- PyMuPDF (PDF parsing)
- python-docx (DOCX parsing)
- openpyxl (XLSX parsing)
- striprtf (RTF parsing)
- sentence-transformers (Nomic embedding)
- requests (deploy to server)

## Part of Project You

Cart Builder is the document ingestion frontend for [Membot](https://github.com/project-you-apps/membot) brain cartridges. Carts are portable, LLM-free, searchable knowledge files that any AI agent can use via MCP.
