import React, { useCallback, useRef, useState } from 'react';
import {
  ArrowDownToLine, ArrowLeftRight, ArrowRight, BadgeCheck, BookOpenText, Check,
  ChevronDown, CircleHelp, Clock3, CloudOff, FileImage, FileInput, FileOutput,
  FileSearch, FileText, Files, Image, LockKeyhole, Menu, MoreHorizontal, ScanText,
  ShieldCheck, Sparkles, Upload, X, Zap
} from 'lucide-react';
let pdfjsPromise;
const getPdfJs = async () => {
  if (!pdfjsPromise) pdfjsPromise = import('pdfjs-dist').then(async lib => {
    const workerUrl = (await import('pdfjs-dist/build/pdf.worker.min.mjs?url')).default;
    lib.GlobalWorkerOptions.workerSrc = workerUrl;
    return lib;
  });
  return pdfjsPromise;
};

const TOOL_GROUPS = [
  { title: 'Convert to PDF', tools: [
    { id: 'image-pdf', label: 'Image to PDF', icon: Image, accepts: 'image/*', formats: 'JPG, PNG, WEBP', tone: 'violet' },
    { id: 'word-pdf', label: 'Word to PDF', icon: FileText, accepts: '.docx,.doc', formats: 'DOCX', tone: 'blue' },
    { id: 'text-pdf', label: 'Text to PDF', icon: FileInput, accepts: '.txt,.md', formats: 'TXT, MD', tone: 'green' },
  ]},
  { title: 'Convert from PDF', tools: [
    { id: 'pdf-image', label: 'PDF to JPG', icon: FileImage, accepts: '.pdf', formats: 'PDF', tone: 'orange' },
    { id: 'pdf-png', label: 'PDF to PNG · 200 DPI', icon: FileImage, accepts: '.pdf', formats: 'PDF', tone: 'violet' },
    { id: 'pdf-text', label: 'PDF to Word', icon: BookOpenText, accepts: '.pdf', formats: 'PDF', tone: 'blue' },
  ]},
  { title: 'OCR & edit', tools: [
    { id: 'ocr-pdf', label: 'Make PDF searchable', icon: ScanText, accepts: '.pdf', formats: 'Scanned PDF', tone: 'violet', featured: true },
    { id: 'ocr-image', label: 'Image to editable text', icon: FileSearch, accepts: 'image/*', formats: 'JPG, PNG, WEBP', tone: 'pink' },
  ]},
];
const ALL_TOOLS = TOOL_GROUPS.flatMap(g => g.tools);
const toolDescriptions = {
  'image-pdf': 'Combine an image into a crisp, shareable PDF.',
  'word-pdf': 'Extract DOCX text into a clean PDF. Original page styling is not retained.',
  'text-pdf': 'Turn plain text or Markdown into a PDF.',
  'pdf-image': 'Export every PDF page as a high-resolution JPG.',
  'pdf-png': 'Lossless PNG page renders at 200 DPI; unlike JPG, PNG adds no compression artifacts.',
  'pdf-text': 'Extract PDF text into an editable Word document.',
  'ocr-pdf': 'Recognize scanned pages and add a hidden, searchable text layer.',
  'ocr-image': 'Read text from an image and edit or export the result.',
};
const iconClass = tone => `tool-icon ${tone}`;
const prettySize = bytes => bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
const downloadBlob = (blob, name) => { const url = URL.createObjectURL(blob); const a = document.createElement('a'); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000); };
const outputName = (name, ext) => `${name.replace(/\.[^.]+$/, '')}.${ext}`;
const pdfDocument = async file => (await getPdfJs()).getDocument({ data: await file.arrayBuffer() }).promise;
const canvasToBlob = canvas => new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('Could not create image.')), 'image/jpeg', .94));
const sanitizePdfText = text => text.replace(/[^\x20-\xFF\n\t]/g, '?');

async function extractPdfText(file, onProgress) {
  const pdf = await pdfDocument(file); let text = '';
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i); const content = await page.getTextContent();
    text += `Page ${i}\n${content.items.map(item => item.str).join(' ')}\n\n`;
    onProgress(Math.round(i / pdf.numPages * 100));
  }
  return text.trim();
}
async function renderPdfJpg(file, onProgress) {
  const pdf = await pdfDocument(file); const outputs = [];
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i); const viewport = page.getViewport({ scale: 1.8 });
    const canvas = document.createElement('canvas'); canvas.width = viewport.width; canvas.height = viewport.height;
    await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
    outputs.push({ blob: await canvasToBlob(canvas), name: outputName(file.name, `page-${String(i).padStart(2, '0')}.jpg`) });
    onProgress(Math.round(i / pdf.numPages * 100));
  }
  return outputs;
}
async function renderPdfPng(file, onProgress) {
  const pdf = await pdfDocument(file); const outputs = [];
  for (let i = 1; i <= pdf.numPages; i++) {
    const page = await pdf.getPage(i); const viewport = page.getViewport({ scale: 200 / 72 });
    const canvas = document.createElement('canvas'); canvas.width = Math.ceil(viewport.width); canvas.height = Math.ceil(viewport.height);
    await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
    const blob = await new Promise((resolve, reject) => canvas.toBlob(value => value ? resolve(value) : reject(new Error('Could not create PNG.')), 'image/png'));
    outputs.push({ blob, name: outputName(file.name, `page-${String(i).padStart(2, '0')}.png`) });
    onProgress(Math.round(i / pdf.numPages * 100));
  }
  return outputs;
}
async function imageAsPdf(file) {
  const { PDFDocument } = await import('pdf-lib');
  const doc = await PDFDocument.create();
  let bytes = await file.arrayBuffer();
  let image;
  if (file.type === 'image/png') image = await doc.embedPng(bytes);
  else if (file.type === 'image/jpeg') image = await doc.embedJpg(bytes);
  else {
    const bitmap = await createImageBitmap(file);
    const canvas = document.createElement('canvas'); canvas.width = bitmap.width; canvas.height = bitmap.height;
    canvas.getContext('2d').drawImage(bitmap, 0, 0); bitmap.close();
    bytes = await new Promise((resolve, reject) => canvas.toBlob(blob => blob ? blob.arrayBuffer().then(resolve) : reject(new Error('Could not decode this image.')), 'image/png'));
    image = await doc.embedPng(bytes);
  }
  const page = doc.addPage([image.width, image.height]);
  page.drawImage(image, { x: 0, y: 0, width: image.width, height: image.height });
  return new Blob([await doc.save()], { type: 'application/pdf' });
}
async function makePdf(text) {
  const { jsPDF } = await import('jspdf');
  const doc = new jsPDF({ unit: 'pt', format: 'a4' });
  const lines = doc.splitTextToSize(text || ' ', 515); let y = 52;
  for (const line of lines) { if (y > 785) { doc.addPage(); y = 52; } doc.text(line, 42, y); y += 16; }
  return doc.output('blob');
}
async function makeDocx(text) {
  const { Document, Packer, Paragraph, TextRun } = await import('docx');
  const lines = (text || '').split(/\r?\n/);
  const doc = new Document({ sections: [{ children: lines.map(line => new Paragraph({ children: [new TextRun(line || ' ')] })) }] });
  return Packer.toBlob(doc);
}
async function recognizeImage(image, worker, onProgress) {
  const { data } = await worker.recognize(image, {}, { text: true, blocks: true });
  onProgress(100);
  return data;
}
async function getOcrWorker(logger) {
  const { createWorker } = await import('tesseract.js');
  return createWorker('eng', 1, { logger });
}

export default function App() {
  const [activeTool, setActiveTool] = useState(ALL_TOOLS[5]);
  const [file, setFile] = useState(null);
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [ocrText, setOcrText] = useState('');
  const [history, setHistory] = useState(() => { try { return JSON.parse(localStorage.getItem('paperflow-history') || '[]'); } catch { return []; } });
  const inputRef = useRef(null);
  const selectTool = tool => { setActiveTool(tool); setFile(null); setResult(null); setError(''); setOcrText(''); setProgress(0); };
  const acceptFile = next => {
    if (!next) return;
    setError(''); setResult(null); setOcrText(''); setFile(next);
    if (next.size > 80 * 1024 * 1024) { setError('That file is over 80 MB. Try a smaller file to keep browser processing responsive.'); setFile(null); }
  };
  const onDrop = e => { e.preventDefault(); setDragging(false); acceptFile(e.dataTransfer.files?.[0]); };
  const remember = (name, action) => {
    const next = [{ id: Date.now(), name, action, at: new Date().toLocaleString(), size: file?.size || 0 }, ...history].slice(0, 5);
    setHistory(next); localStorage.setItem('paperflow-history', JSON.stringify(next));
  };
  const run = useCallback(async () => {
    if (!file || busy) return;
    setBusy(true); setError(''); setResult(null); setProgress(0);
    const progressCb = n => setProgress(Math.max(0, Math.min(100, n)));
    try {
      let output;
      switch (activeTool.id) {
        case 'image-pdf': {
          output = { blob: await imageAsPdf(file), name: outputName(file.name, 'pdf'), label: 'PDF created' }; break;
        }
        case 'word-pdf': {
          if (!file.name.toLowerCase().endsWith('.docx')) throw new Error('Please choose a .docx file. Legacy .doc files are not supported in browser mode.');
          const mammoth = await import('mammoth/mammoth.browser');
          const parsed = await mammoth.default.extractRawText({ arrayBuffer: await file.arrayBuffer() });
          output = { blob: await makePdf(parsed.value), name: outputName(file.name, 'pdf'), label: 'PDF created' }; break;
        }
        case 'text-pdf': {
          output = { blob: await makePdf(await file.text()), name: outputName(file.name, 'pdf'), label: 'PDF created' }; break;
        }
        case 'pdf-image': {
          const items = await renderPdfJpg(file, progressCb);
          if (items.length === 1) output = { ...items[0], label: 'JPG image created' };
          else output = { items, label: `${items.length} JPG pages ready` };
          break;
        }
        case 'pdf-png': {
          const items = await renderPdfPng(file, progressCb);
          if (items.length === 1) output = { ...items[0], label: 'Lossless PNG page created (200 DPI)' };
          else output = { items, label: `${items.length} lossless PNG pages ready (200 DPI)` };
          break;
        }
        case 'pdf-text': {
          const text = await extractPdfText(file, progressCb);
          output = { blob: await makeDocx(text), name: outputName(file.name, 'docx'), label: 'Editable Word file created' }; break;
        }
        case 'ocr-image': {
          const worker = await getOcrWorker(m => { if (m.status === 'recognizing text') progressCb(Math.round(m.progress * 100)); });
          try { const data = await recognizeImage(file, worker, progressCb); setOcrText(data.text || ''); output = { text: data.text || '', label: 'Text recognized' }; }
          finally { await worker.terminate(); }
          break;
        }
        case 'ocr-pdf': {
          const { PDFDocument, StandardFonts, rgb } = await import('pdf-lib');
          const src = await pdfDocument(file); const docBytes = await file.arrayBuffer(); const edited = await PDFDocument.load(docBytes);
          const font = await edited.embedFont(StandardFonts.Helvetica); const worker = await getOcrWorker(m => { if (m.status === 'recognizing text') progressCb(Math.round(m.progress * 100)); });
          let allText = '';
          try {
            for (let i = 1; i <= src.numPages; i++) {
              const original = await src.getPage(i); const view = original.getViewport({ scale: 1.7 });
              const canvas = document.createElement('canvas'); canvas.width = view.width; canvas.height = view.height;
              await original.render({ canvasContext: canvas.getContext('2d'), viewport: view }).promise;
              const { data } = await worker.recognize(canvas, {}, { text: true, blocks: true }); allText += `Page ${i}\n${data.text || ''}\n\n`;
              const target = edited.getPage(i - 1); const { width, height } = target.getSize();
              for (const word of data.words || []) {
                if (!word.text?.trim()) continue;
                const bounds = word.bbox; const x = bounds.x0 / canvas.width * width;
                const y = height - bounds.y1 / canvas.height * height;
                const size = Math.max(3, (bounds.y1 - bounds.y0) / canvas.height * height * .88);
                try { target.drawText(sanitizePdfText(word.text), { x, y, size, font, color: rgb(0, 0, 0), opacity: 0 }); } catch { /* Skip words the standard PDF font cannot encode. */ }
              }
              progressCb(Math.round(i / src.numPages * 100));
            }
          } finally { await worker.terminate(); }
          setOcrText(allText.trim());
          output = { blob: new Blob([await edited.save()], { type: 'application/pdf' }), name: outputName(file.name, 'searchable.pdf'), label: 'Searchable PDF created', extracted: allText.trim() };
          break;
        }
        default: throw new Error('This conversion is not available.');
      }
      setProgress(100); setResult(output); remember(file.name, activeTool.label);
    } catch (err) {
      console.error(err); setError(err?.message || 'Something went wrong while processing this file.');
    } finally { setBusy(false); }
  }, [file, busy, activeTool, history]);
  const exportText = async type => {
    const text = ocrText || result?.text || '';
    if (type === 'txt') downloadBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), outputName(file?.name || 'recognized', 'txt'));
    else if (type === 'docx') downloadBlob(await makeDocx(text), outputName(file?.name || 'recognized', 'docx'));
    else downloadBlob(await makePdf(text), outputName(file?.name || 'recognized', 'pdf'));
  };
  const canRun = file && !busy;

  return <div className="app-shell">
    <aside className="sidebar">
      <a className="brand" href="#top" aria-label="Paperflow home"><span className="brand-mark"><Files size={19} strokeWidth={2.4}/></span><span>paperflow<span className="brand-period">.</span></span></a>
      <div className="sidebar-scroll">
        <div className="side-label">WORKSPACE</div>
        <button className="nav-item selected"><Zap size={17}/><span>All tools</span><span className="nav-count">{ALL_TOOLS.length}</span></button>
        <button className="nav-item" onClick={() => document.getElementById('recent')?.scrollIntoView({ behavior: 'smooth' })}><Clock3 size={17}/><span>Recent files</span></button>
        <div className="side-label tools-label">TOOLS</div>
        {TOOL_GROUPS.map(group => <section className="side-group" key={group.title}><div className="side-group-title">{group.title}</div>{group.tools.map(tool => <button key={tool.id} className={`nav-item ${activeTool.id === tool.id ? 'nav-active' : ''}`} onClick={() => selectTool(tool)}><tool.icon size={16}/><span>{tool.label}</span></button>)}</section>)}
      </div>
      <div className="sidebar-bottom"><div className="privacy-card"><span className="privacy-icon"><LockKeyhole size={16}/></span><div><strong>Your files stay yours</strong><small>Processed on this device. Never uploaded.</small></div><Check size={14} className="privacy-check"/></div><button className="help-link" onClick={() => document.getElementById('privacy-note')?.scrollIntoView({ behavior: 'smooth' })}><CircleHelp size={16}/> Help & privacy</button><div className="side-footer">PAPERFLOW STUDIO <span>·</span> FREE</div></div>
    </aside>
    <main className="main" id="top">
      <header className="topbar"><div className="crumb"><span>Workspace</span><span className="crumb-slash">/</span><strong>{activeTool.label}</strong></div><div className="top-actions"><span className="secure-pill"><ShieldCheck size={14}/> Private by design</span><button className="avatar" title="Paperflow workspace">P</button></div></header>
      <div className="page-content">
        <section className="welcome"><div><div className="eyebrow"><Sparkles size={14}/> DOCUMENT WORKSPACE</div><h1>Make your files <span>work for you.</span></h1><p>Convert, recognize, and organize documents—all right here in your browser.</p></div><div className="welcome-art" aria-hidden="true"><div className="art-circle"></div><div className="art-paper"><span className="art-line long"></span><span className="art-line"></span><span className="art-line short"></span><span className="art-stamp"><ScanText size={19}/></span></div><div className="art-spark spark-one">✳</div><div className="art-spark spark-two">✦</div></div></section>
        <section className="workspace-grid">
          <div className="panel convert-panel">
            <div className="panel-heading"><div><span className={`heading-icon ${activeTool.tone}`}><activeTool.icon size={19}/></span><div><h2>{activeTool.label}</h2><p>{toolDescriptions[activeTool.id]}</p></div></div><button className="more-btn" title="More options"><MoreHorizontal size={20}/></button></div>
            {!file ? <div className={`dropzone ${dragging ? 'drag-over' : ''}`} onDragOver={e => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)} onDrop={onDrop} onClick={() => inputRef.current?.click()} role="button" tabIndex={0} onKeyDown={e => e.key === 'Enter' && inputRef.current?.click()}>
              <input ref={inputRef} type="file" accept={activeTool.accepts} hidden onChange={e => acceptFile(e.target.files?.[0])}/><div className="upload-orbit"><Upload size={22}/><span className="orbit-plus">+</span></div><h3>Drop your file here</h3><p>or <button className="browse-link" onClick={e => { e.stopPropagation(); inputRef.current?.click(); }}>browse files</button> from your device</p><span className="file-limit">{activeTool.formats} <i>·</i> UP TO 80 MB</span>
            </div> : <div className="file-card"><div className={`file-type ${file.type === 'application/pdf' ? 'type-pdf' : file.type.startsWith('image/') ? 'type-image' : 'type-doc'}`}>{file.type === 'application/pdf' ? <FileText size={20}/> : file.type.startsWith('image/') ? <Image size={20}/> : <FileText size={20}/>}</div><div className="file-details"><strong>{file.name}</strong><span>{prettySize(file.size)} <i>·</i> Ready to process</span></div><button className="remove-file" onClick={() => { setFile(null); setResult(null); setOcrText(''); }} aria-label="Remove file"><X size={17}/></button></div>}
            {error && <div className="error-message"><X size={15}/>{error}</div>}
            {busy && <div className="progress-block"><div className="progress-meta"><span>{activeTool.id.startsWith('ocr') ? 'Recognizing page content…' : 'Working on your file…'}</span><span>{progress}%</span></div><div className="progress-track"><span style={{ width: `${progress}%` }}/></div><small>Keep this tab open while processing runs locally.</small></div>}
            {result && <div className="result-card"><div className="success-badge"><BadgeCheck size={18}/></div><div className="result-copy"><strong>{result.label}</strong><span>{result.name || 'Your text is ready to edit'}</span></div>{result.blob && <button className="download-button" onClick={() => downloadBlob(result.blob, result.name)}><ArrowDownToLine size={16}/> Download</button>}</div>}
            {result?.items?.length > 0 && <div className="pages-list">{result.items.map(item => <div className="page-output" key={item.name}><Image size={16}/><span>{item.name}</span><button onClick={() => downloadBlob(item.blob, item.name)}><ArrowDownToLine size={15}/></button></div>)}</div>}
            <div className="convert-footer"><div className="local-note"><LockKeyhole size={14}/><span>100% local processing</span></div><button className="primary-button" disabled={!canRun} onClick={run}>{busy ? <><span className="button-spinner"/> Processing</> : <>{activeTool.id.startsWith('ocr') ? 'Recognize text' : 'Convert file'} <ArrowRight size={16}/></>}</button></div>
            {(activeTool.id.startsWith('ocr') && (result || ocrText)) && <div className="text-editor"><div className="editor-heading"><div><strong>Recognized text</strong><span>Edit the text below, then export a copy.</span></div><span className="edit-tag">EDITABLE</span></div><textarea value={ocrText} onChange={e => setOcrText(e.target.value)} placeholder="Recognized text will appear here…" aria-label="Recognized editable text"/><div className="export-row"><span>Export text as</span><button onClick={() => exportText('txt')}>.TXT</button><button onClick={() => exportText('docx')}>.DOCX</button><button onClick={() => exportText('pdf')}>.PDF</button></div></div>}
          </div>
          <aside className="right-column"><div className="insight-card"><div className="insight-top"><span className="insight-icon"><ScanText size={18}/></span><span className="recommend-label">GOOD TO KNOW</span></div><h3>Scanned document?</h3><p>A scan is a picture of text. Use OCR to recognize its words, make it searchable, and export editable text.</p><button className="text-action" onClick={() => selectTool(ALL_TOOLS.find(t => t.id === 'ocr-pdf'))}>Try PDF OCR <ArrowRight size={15}/></button><div className="insight-decoration">Aa</div></div><div className="how-card"><div className="how-title"><span className="how-icon"><ShieldCheck size={16}/></span><strong>Private by default</strong></div><p>Your documents never leave this browser. Files are processed locally and are not saved to a server.</p><div className="how-foot"><CloudOff size={14}/> DOCUMENT NEVER UPLOADED</div></div><div className="tip-card"><div className="tip-icon"><Zap size={15}/></div><div><strong>Quick tip</strong><p>For clearer OCR, upload a sharp scan with straight, well-lit pages.</p></div></div></aside>
        </section>
        <section className="tools-section"><div className="section-heading"><div><span className="eyebrow">PICK UP WHERE YOU LEFT OFF</span><h2>Explore all tools</h2></div><span className="tools-caption">{ALL_TOOLS.length} browser-based tools</span></div><div className="tool-groups">{TOOL_GROUPS.map(group => <div className="tool-group" key={group.title}><h3>{group.title}</h3><div className="tool-cards">{group.tools.map(tool => <button className={`tool-card ${activeTool.id === tool.id ? 'tool-selected' : ''}`} key={tool.id} onClick={() => selectTool(tool)}><span className={iconClass(tool.tone)}><tool.icon size={18}/></span><strong>{tool.label}</strong><span className="card-arrow"><ArrowRight size={15}/></span>{tool.featured && <i className="feature-dot"/>}</button>)}</div></div>)}</div></section>
        <section className="recent-section" id="recent"><div className="section-heading recent-heading"><div><span className="eyebrow">YOUR WORKSPACE</span><h2>Recent activity</h2></div>{history.length > 0 && <button className="clear-history" onClick={() => { setHistory([]); localStorage.removeItem('paperflow-history'); }}>Clear history</button>}</div>{history.length ? <div className="history-list">{history.map(item => <div className="history-row" key={item.id}><div className="history-icon"><FileText size={17}/></div><div className="history-file"><strong>{item.name}</strong><span>{item.action} <i>·</i> {item.size ? prettySize(item.size) : 'Browser processed'}</span></div><span className="history-date">{item.at}</span><Check className="history-check" size={16}/></div>)}</div> : <div className="empty-history"><div className="empty-clock"><Clock3 size={18}/></div><div><strong>Your recent files will show up here</strong><span>Conversions are kept on this device only.</span></div></div>}</section>
        <footer className="page-footer" id="privacy-note"><span>paperflow<span className="brand-period">.</span> <i>Simple tools. Thoughtful privacy.</i></span><span><LockKeyhole size={13}/> Your files stay on your device</span></footer>
      </div>
    </main>
  </div>;
}
