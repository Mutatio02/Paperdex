import { useEffect, useMemo, useRef, useState } from "react";
import { Document, Page, pdfjs } from "react-pdf";
import "react-pdf/dist/Page/AnnotationLayer.css";
import "react-pdf/dist/Page/TextLayer.css";
import {
  ArrowLeft,
  ArrowRight,
  ArrowSquareOut,
  ArrowsOutSimple,
  CircleNotch,
  FileText,
  Minus,
  Plus,
} from "@phosphor-icons/react";

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url,
).toString();

const DEFAULT_PDF_SCALE = 0.7;

function LazyPdfPage({
  pageNumber,
  pageWidth,
  scale,
  scrollRoot,
  onVisible,
  registerElement,
}) {
  const pageRef = useRef(null);
  const [isNearViewport, setIsNearViewport] = useState(pageNumber <= 2);
  const [aspectRatio, setAspectRatio] = useState(1.294);

  useEffect(() => {
    const element = pageRef.current;
    if (!element || !scrollRoot) return undefined;
    const observer = new IntersectionObserver(
      ([entry]) => {
        setIsNearViewport(entry.isIntersecting);
        if (entry.isIntersecting && entry.intersectionRatio >= 0.28) {
          onVisible(pageNumber);
        }
      },
      {
        root: scrollRoot,
        rootMargin: "900px 0px",
        threshold: [0, 0.28, 0.6],
      },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [onVisible, pageNumber, scrollRoot]);

  const renderedWidth = Math.max(260, Math.round(pageWidth * scale));
  const placeholderHeight = Math.round(renderedWidth * aspectRatio);

  return (
    <div
      ref={(element) => {
        pageRef.current = element;
        registerElement(pageNumber, element);
      }}
      className="pdf-page-shell"
      data-page-number={pageNumber}
      style={{ minHeight: placeholderHeight }}
      aria-label={`Page ${pageNumber}`}
    >
      {isNearViewport ? (
        <Page
          pageNumber={pageNumber}
          width={renderedWidth}
          devicePixelRatio={Math.min(window.devicePixelRatio || 1, 2)}
          renderAnnotationLayer
          renderTextLayer
          onLoadSuccess={(page) => {
            if (page.view?.[2] && page.view?.[3]) {
              setAspectRatio(page.view[3] / page.view[2]);
            }
          }}
          loading={<div className="pdf-page-placeholder">Rendering page {pageNumber}…</div>}
        />
      ) : (
        <div className="pdf-page-placeholder">Page {pageNumber}</div>
      )}
    </div>
  );
}

export default function PaperReader({ fileUrl, externalUrl, title }) {
  const viewportRef = useRef(null);
  const pageElements = useRef(new Map());
  const [scrollRoot, setScrollRoot] = useState(null);
  const [numPages, setNumPages] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [pageDraft, setPageDraft] = useState("1");
  const [containerWidth, setContainerWidth] = useState(760);
  const [scale, setScale] = useState(DEFAULT_PDF_SCALE);
  const [loadState, setLoadState] = useState("loading");
  const [loadProgress, setLoadProgress] = useState(0);
  const documentFile = useMemo(() => ({ url: fileUrl }), [fileUrl]);

  useEffect(() => {
    const viewport = viewportRef.current;
    setScrollRoot(viewport);
    if (!viewport) return undefined;
    const updateWidth = () => {
      setContainerWidth(Math.max(280, viewport.clientWidth - 34));
    };
    updateWidth();
    const observer = new ResizeObserver(updateWidth);
    observer.observe(viewport);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    setLoadState("loading");
    setLoadProgress(0);
    setCurrentPage(1);
    setPageDraft("1");
    setNumPages(0);
    setScale(DEFAULT_PDF_SCALE);
    pageElements.current.clear();
  }, [fileUrl]);

  useEffect(() => {
    setPageDraft(String(currentPage));
  }, [currentPage]);

  function registerElement(pageNumber, element) {
    if (element) pageElements.current.set(pageNumber, element);
    else pageElements.current.delete(pageNumber);
  }

  function goToPage(value) {
    if (!numPages) return;
    const nextPage = Math.min(numPages, Math.max(1, Number(value) || 1));
    setCurrentPage(nextPage);
    setPageDraft(String(nextPage));
    pageElements.current.get(nextPage)?.scrollIntoView({
      behavior: "smooth",
      block: "start",
    });
  }

  return (
    <div className="pdf-reader" aria-label={`Paper reader: ${title}`}>
      <div className="pdf-reader-head">
        <span><FileText size={17} />Original arXiv paper</span>
        <a href={externalUrl} target="_blank" rel="noreferrer">
          Open original <ArrowSquareOut size={14} />
        </a>
      </div>

      <div className="pdf-reader-toolbar" role="toolbar" aria-label="PDF reader controls">
        <button type="button" onClick={() => goToPage(currentPage - 1)} disabled={currentPage <= 1} aria-label="Previous page"><ArrowLeft size={17} /></button>
        <label className="pdf-page-control">
          <span className="sr-only">Current page</span>
          <input
            inputMode="numeric"
            value={pageDraft}
            onChange={(event) => setPageDraft(event.target.value.replace(/\D/g, ""))}
            onBlur={() => goToPage(pageDraft)}
            onKeyDown={(event) => {
              if (event.key === "Enter") goToPage(pageDraft);
            }}
          />
          <span>/ {numPages || "—"}</span>
        </label>
        <button type="button" onClick={() => goToPage(currentPage + 1)} disabled={!numPages || currentPage >= numPages} aria-label="Next page"><ArrowRight size={17} /></button>
        <span className="pdf-toolbar-divider" aria-hidden="true" />
        <button type="button" onClick={() => setScale((value) => Math.max(0.7, Number((value - 0.1).toFixed(1))))} disabled={scale <= 0.7} aria-label="Zoom out"><Minus size={17} /></button>
        <span className="pdf-zoom-value">{Math.round(scale * 100)}%</span>
        <button type="button" onClick={() => setScale((value) => Math.min(2, Number((value + 0.1).toFixed(1))))} disabled={scale >= 2} aria-label="Zoom in"><Plus size={17} /></button>
        <button type="button" className="pdf-fit-button" onClick={() => setScale(1)} aria-label="Fit PDF to available width"><ArrowsOutSimple size={17} /><span>Fit width</span></button>
      </div>

      <div ref={viewportRef} className="pdf-reader-viewport">
        <Document
          file={documentFile}
          loading={null}
          onLoadProgress={({ loaded, total }) => {
            setLoadProgress(total ? Math.round((loaded / total) * 100) : 0);
          }}
          onLoadSuccess={({ numPages: loadedPages }) => {
            setNumPages(loadedPages);
            setLoadState("ready");
          }}
          onLoadError={() => setLoadState("error")}
          error={null}
        >
          {loadState === "ready" && Array.from({ length: numPages }, (_, index) => (
            <LazyPdfPage
              key={index + 1}
              pageNumber={index + 1}
              pageWidth={containerWidth}
              scale={scale}
              scrollRoot={scrollRoot}
              onVisible={setCurrentPage}
              registerElement={registerElement}
            />
          ))}
        </Document>

        {loadState === "loading" && (
          <div className="pdf-loading" role="status">
            <CircleNotch className="loading" size={23} />
            <strong>Preparing the paper reader…</strong>
            <span>{loadProgress ? `${loadProgress}% downloaded` : "Loading the original PDF from arXiv"}</span>
          </div>
        )}
        {loadState === "error" && (
          <div className="pdf-loading pdf-error" role="alert">
            <FileText size={25} />
            <strong>The in-workspace reader could not load this PDF.</strong>
            <a href={externalUrl} target="_blank" rel="noreferrer">Open the original arXiv PDF <ArrowSquareOut size={14} /></a>
          </div>
        )}
      </div>
    </div>
  );
}
