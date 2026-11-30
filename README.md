<img src="piedf/assets/piedf.svg" alt="" width="96" align="right">

# PieDF

Lettore PDF leggero e portatile per Windows 10 e 11. Apri, leggi, cerca e stampa i tuoi PDF, compila i moduli e firma i documenti con la tua firma, senza installare niente. Gratuito e libero.

![PieDF con un documento aperto e il pannello delle pagine](docs/img/lettura.png)

> **English** — PieDF is a lightweight, portable PDF reader for Windows 10/11. It opens, searches and prints PDFs, fills in PDF forms, lets you sign documents with a drawn, typed or image signature, adds editable text boxes and freehand drawings, reorganizes pages (reorder, rotate, insert, extract, delete) and can seal a signed PDF with a personal digital seal so that later changes are detected. No installer: unzip and run `PieDF.exe`; to uninstall, delete the folder. Free software under the [AGPL-3.0](LICENSE). The ready-to-use build will be available as a paid download; the source code is free and you can build it yourself ([docs/sviluppo.md](docs/sviluppo.md)).

## Cosa fa

- **Leggere**: scorrimento continuo, zoom, pannello laterale con le miniature delle pagine e l'indice del documento, link cliccabili. Riapre ogni file alla pagina dove l'avevi lasciato.
- **Cercare e copiare**: trova una parola in tutto il documento e seleziona il testo per copiarlo.
- **Firmare**: crea la tua firma (o le iniziali) disegnandola, scrivendola in corsivo o da una foto, e mettila dove serve. Le firme restano salvate per le volte successive, e da «Le mie firme» puoi importare quelle di un'altra cartella di PieDF.
- **Compilare i moduli**: caselle di testo, spunte e scelte dei moduli PDF.
- **Scrivere e disegnare**: aggiungi caselle di testo (con i font installati sul PC: il PDF si vede uguale anche dove quel font non c'è), la data, tratti a mano libera ed evidenziazioni, modificabili anche dopo il salvataggio.
- **Organizzare le pagine**: riordina, ruota, elimina pagine, inserisci pagine da altri PDF ed estraine una parte in un file nuovo.
- **Salvare e bloccare**: sigilla il PDF firmato con un sigillo digitale personale, così ogni modifica fatta dopo con un altro programma viene segnalata da chi controlla le firme. Su richiesta aggiunge una data certa (marca temporale).
- **Firmare digitalmente, anche in più persone**: File › Firma digitalmente… aggiunge la tua firma digitale e la firma visiva che hai piazzato, lasciando firmare altri dopo di te. Chi riceve il PDF firmato può compilare i campi, piazzare la sua firma e firmare digitalmente a sua volta: le firme precedenti restano valide. Su un PDF con firme digitali tutte le altre modifiche sono disattivate, perché le renderebbero non valide. Chi firma per primo può anche permettere dopo di sé solo altre firme e la compilazione dei campi.
- **Certificati**: da Strumenti › Certificati… fai una copia di sicurezza del sigillo personale (protetta da una password) per portarlo su un altro PC, oppure importa un certificato .p12/.pfx (per esempio quello della tua azienda) e firma con quello. Se ne hai più di uno, scegli con quale bloccare o firmare il PDF.
- **PDF bloccati**: aprendo un PDF bloccato (anche da altri programmi) una barra dice chi l'ha bloccato e quando, e avvisa in rosso se è stato modificato dopo. Il documento si può leggere, cercare, copiare e stampare, ma non modificare; «Salva con nome» ne salva una copia identica, con il sigillo intatto.
- **Firme digitali ricevute**: se un PDF ha firme digitali, la scheda **Firme** del pannello laterale dice per ognuna chi ha firmato e quando, se il documento è stato modificato dopo e se l'identità è garantita da un certificato riconosciuto da Windows. Un clic porta al campo della firma; con il tasto destro salvi la versione esatta che era stata firmata o guardi i dettagli del certificato. La revoca dei certificati non si controlla (servirebbe internet).
- **Stampare** quello che vedi, firme comprese.
- **Informazioni**: dal menu Aiuto vedi la versione, la licenza e il link al codice sorgente.

![Una firma messa su un contratto](docs/img/firma.png)

![La ricerca nel documento](docs/img/ricerca.png)

## Scaricare e usare

1. Procurati lo zip di PieDF (vedi [Versione pronta o codice libero](#versione-pronta-o-codice-libero)) e scompattalo dove vuoi: Documenti, Desktop, una chiavetta USB.
2. Avvia `PieDF\PieDF.exe`. Non c'è niente da installare.
3. La prima volta Windows può mostrare «PC protetto da Windows»: PieDF non ha ancora una firma digitale, quindi Windows non ne conosce l'autore. Clicca **Ulteriori informazioni** → **Esegui comunque**. Il codice di ogni versione è pubblico in questo repository.

Le tue firme e le impostazioni stanno nella cartella `PieDF\data`: copiando la cartella di PieDF te le porti dietro. Se PieDF è in una cartella dove non può scrivere, le salva in `%APPDATA%\PieDF`. Una versione nuova, al primo avvio, propone di copiare firme e impostazioni dalla precedente.

**Aprire i PDF con PieDF**: tasto destro su un PDF → *Apri con* → *Scegli un'altra app* → *Cerca un'altra app in questo PC* e scegli `PieDF.exe`. Spuntando *Usa sempre quest'app* PieDF diventa il lettore predefinito. Puoi anche trascinare un PDF sull'icona di PieDF o nella finestra.

**Disinstallare**: cancella la cartella di PieDF (e `%APPDATA%\PieDF`, se esiste).

## Versione pronta o codice libero

PieDF è software libero e lo resta: il codice è tutto qui, con la licenza [AGPL-3.0](LICENSE).

- **Versione pronta all'uso** (a pagamento, in arrivo): lo zip con `PieDF.exe` già compilato e provato su Windows, da scompattare e avviare. Comprarla è anche il modo più semplice per sostenere il progetto.
- **Codice libero** (gratis): puoi compilare PieDF da te con Python 3.12 seguendo [docs/sviluppo.md](docs/sviluppo.md#costruire-lexe); il risultato è lo stesso. Il codice di ogni versione è nelle [Release](https://github.com/dellaluca/PieDF/releases).

## Scorciatoie

| Tasto | Azione |
|---|---|
| Ctrl+O / Ctrl+S / Ctrl+P | Apri / Salva / Stampa |
| Ctrl+W | Chiudi il documento |
| Ctrl+F, F3 / Maiusc+F3 | Cerca, risultato successivo / precedente |
| Ctrl+C / Ctrl+A | Copia il testo selezionato / Seleziona tutto |
| Ctrl+rotella, Ctrl++ / Ctrl+− | Zoom |
| Ctrl+1 | Dimensione reale |
| Ctrl+G | Vai a pagina |
| Ctrl+PgSu / Ctrl+PgGiù | Pagina precedente / successiva |
| Alt+← / Alt+→ | Indietro / Avanti dopo aver seguito un link |
| F4 | Pannello laterale |
| Ctrl+T / Ctrl+D | Aggiungi testo / Disegna |
| Ctrl+Maiusc+O | Organizza pagine |
| Spazio + trascina, tasto centrale | Sposta il foglio |

## Privacy

PieDF non invia dati in rete. I soli collegamenti verso l'esterno sono:

- l'apertura di un link contenuto in un PDF (nel browser o nel programma di posta), solo dopo il clic e la conferma dell'indirizzo (lo stesso vale per i link della finestra Informazioni);
- la **data certa** di «Salva e blocca» e di «Firma digitalmente», solo se spunti «Aggiungi data certa»: PieDF chiede una marca temporale a un servizio pubblico e gratuito di marche temporali inviando solo un'impronta del documento, mai il documento o il tuo nome. La casella è spenta finché non la scegli tu.

Il sigillo personale di «Salva e blocca» e «Firma digitalmente» si crea sul tuo PC e la sua chiave resta nella cartella dei dati, protetta con il tuo utente di Windows. Lo stesso vale per i certificati che importi: il file .p12/.pfx e la sua password non vengono conservati. Il controllo delle firme digitali dei PDF che apri avviene tutto sul tuo PC, con i certificati già presenti in Windows, senza collegarsi a internet.

*Privacy policy*: this program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it.

## Licenza

PieDF è software libero: puoi usarlo, studiarlo, modificarlo e ridistribuirlo secondo la [GNU Affero General Public License v3.0](LICENSE). Usa [PyMuPDF](https://pymupdf.readthedocs.io/) (AGPL-3.0) e [Qt for Python](https://doc.qt.io/qtforpython-6/) (LGPL-3.0).

Vuoi contribuire o costruire PieDF da te? Vedi [docs/sviluppo.md](docs/sviluppo.md) e le [issue](https://github.com/dellaluca/PieDF/issues).
