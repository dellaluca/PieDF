<img src="piedf/assets/piedf.svg" alt="" width="96" align="right">

# PieDF

A lightweight, portable PDF reader for Windows 10 and 11. Open, read, search and print your PDFs, fill in forms and sign documents with your own signature, without installing anything. Free and open source.

![PieDF with a document open and the pages panel](docs/img/lettura.png)

## What it does

- **Read**: continuous scrolling, zoom, a side panel with page thumbnails and the document's table of contents, clickable links. Every file reopens at the page where you left it.
- **Search and copy**: find a word in the whole document and select text to copy it.
- **Sign**: create your signature (or initials) by drawing it, typing it in a handwriting font or from a photo, and put it where it's needed. Signatures are kept for next time, and from "My Signatures" you can import those of another PieDF folder.
- **Fill in forms**: text fields, checkboxes and choices of PDF forms.
- **Write and draw**: add text boxes (with the fonts installed on your PC: the PDF looks the same where that font is missing), the date, freehand strokes and highlights, still editable after saving.
- **Organize pages**: reorder, rotate and delete pages, insert pages from other PDFs and extract some of them into a new file.
- **Save and lock**: seal the signed PDF with a personal digital seal, so any later change made with another program is reported by whoever checks the signatures. On request it adds a trusted date (timestamp).
- **Sign digitally, even several people**: File › Sign Digitally… adds your digital signature and the visual signature you placed, letting others sign after you. Whoever receives the signed PDF can fill in the fields, place their signature and sign digitally in turn: the earlier signatures stay valid. On a PDF with digital signatures every other change is disabled, because it would invalidate them. The first signer can also allow only other signatures and form filling after them.
- **Smart cards and USB tokens**: in "Sign with:" choose **Smart card or USB token…** to sign or lock with the certificate on your signature card, USB token or Italian electronic identity card (CIE). The card's own program (middleware) must be installed; PieDF finds it, shows the certificates and asks the PIN. With a qualified signature certificate the PDF gets a qualified electronic signature; the CIE certificate is meant for authentication, so its signature is not a qualified one, and PieDF says so.
- **Certificates**: from Tools › Certificates… make a backup of the personal seal (protected by a password) to move it to another PC, or import a .p12/.pfx certificate (for example your company's) and sign with it. If you have more than one, choose which one locks or signs the PDF.
- **Locked PDFs**: when you open a locked PDF (also locked by other programs), a bar says who locked it and when, and warns in red if it was modified afterwards. The document can be read, searched, copied and printed, but not edited; "Save As" saves an identical copy, with the seal intact.
- **Digital signatures you receive**: if a PDF has digital signatures, the **Signatures** tab of the side panel shows for each one who signed and when, whether the document was modified afterwards and whether the identity is guaranteed by a certificate recognized by Windows. A click takes you to the signature field; with the right button you save the exact version that was signed or look at the certificate details. Certificate revocation is not checked (it would need the internet).
- **Print** what you see, signatures included.
- **Language**: English or Italian, chosen automatically from the Windows language; you can change it in View › Language.
- **About**: the Help menu shows the version, the license and the link to the source code.

![A signature placed on a contract](docs/img/firma.png)

![Searching the document](docs/img/ricerca.png)

## Download and use

1. Get the PieDF zip (see [Ready-made build or free source](#ready-made-build-or-free-source)) and unzip it wherever you like: Documents, Desktop, a USB stick.
2. Start `PieDF\PieDF.exe`. There is nothing to install.
3. The first time, Windows may show "Windows protected your PC": PieDF does not have a digital signature yet, so Windows doesn't know its author. Click **More info** → **Run anyway**. The code of every version is public in this repository.

Your signatures and settings are in the `PieDF\data` folder: copy the PieDF folder and they come with you. If PieDF is in a folder where it cannot write, it saves them in `%APPDATA%\PieDF`. A new version, the first time it starts, offers to copy signatures and settings from the previous one.

**Open PDFs with PieDF**: right-click a PDF → *Open with* → *Choose another app* → *Look for another app on this PC* and choose `PieDF.exe`. Ticking *Always use this app* makes PieDF the default reader. You can also drag a PDF onto the PieDF icon or into its window.

**Uninstall**: delete the PieDF folder (and `%APPDATA%\PieDF`, if it exists).

## Ready-made build or free source

PieDF is free software and will stay so: all the code is here, under the [AGPL-3.0](LICENSE) license.

- **Ready-to-use build** (paid, coming soon): the zip with `PieDF.exe` already built and tested on Windows, to unzip and run. Buying it is also the easiest way to support the project.
- **Free source** (free of charge): you can build PieDF yourself with Python 3.12 by following [docs/development.md](docs/development.md#building-the-exe); the result is the same. The code of every version is in the [Releases](https://github.com/dellaluca/PieDF/releases).

## Shortcuts

| Key | Action |
|---|---|
| Ctrl+O / Ctrl+S / Ctrl+P | Open / Save / Print |
| Ctrl+W | Close the document |
| Ctrl+F, F3 / Shift+F3 | Find, next / previous result |
| Ctrl+C / Ctrl+A | Copy the selected text / Select all |
| Ctrl+wheel, Ctrl++ / Ctrl+− | Zoom |
| Ctrl+1 | Actual size |
| Ctrl+G | Go to page |
| Ctrl+PgUp / Ctrl+PgDn | Previous / next page |
| Alt+← / Alt+→ | Back / Forward after following a link |
| F4 | Side panel |
| Ctrl+T or T / Ctrl+D | Add text / Draw |
| D | Add today's date |
| S | Sign: your saved signatures, or a new one |
| P / Shift+P | Pen / Highlighter |
| Ctrl+Shift+O | Organize pages |
| Space + drag, middle button | Move the page |

## Privacy

PieDF does not send data over the network. The only connections to the outside are:

- opening a link contained in a PDF (in the browser or the mail program), only after the click and the confirmation of the address (the same goes for the links of the About window);
- the **trusted date** of "Save and Lock" and "Sign Digitally", only if you tick "Add a trusted date": PieDF asks a public, free timestamping service for a timestamp, sending only a fingerprint of the document, never the document or your name. The box stays off until you choose it.

The personal seal of "Save and Lock" and "Sign Digitally" is created on your PC and its key stays in the data folder, protected with your Windows user. The same goes for the certificates you import: the .p12/.pfx file and its password are not kept. With a smart card or token the key never leaves the card: PieDF hands the PIN only to the card's program and never saves it, and nothing goes over the network. The digital signatures of the PDFs you open are checked entirely on your PC, with the certificates already present in Windows, without connecting to the internet.

*Privacy policy*: this program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

## License

PieDF is free software: you can use, study, modify and redistribute it under the [GNU Affero General Public License v3.0](LICENSE). It uses [PyMuPDF](https://pymupdf.readthedocs.io/) (AGPL-3.0) and [Qt for Python](https://doc.qt.io/qtforpython-6/) (LGPL-3.0).

Want to contribute or build PieDF yourself? See [docs/development.md](docs/development.md) and the [issues](https://github.com/dellaluca/PieDF/issues).

To translate PieDF into another language, add a dictionary to `piedf/locales` (see [docs/development.md](docs/development.md#translations)).
