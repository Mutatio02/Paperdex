import IntegrationSettings from "./IntegrationSettings.jsx";
import ThemeToggle from "./ThemeToggle.jsx";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";
import ResearchOverview, { ResourceEntry, workspaceViews } from "./ResearchOverview.jsx";
import GeminiRecommendations from "./GeminiRecommendations.jsx";
import ConferenceDeadlineList from "./ConferenceDeadlineList.jsx";
import { deadlineTimeZones, loadDeadlineTimeZone, localTimeZone, saveDeadlineTimeZone } from "./deadline-time.js";
import {
  createPaperWorkspace,
  exportWorkspaceToZotero,
  getConferenceDeadlines,
  getIntegrationStatus,
  getPaperWorkspace,
  getPaperSuggestions,
  getWorkspacePdfUrl,
  getWorkspaceCitations,
  getWorkspaceRelatedPapers,
  refreshWorkspaceSources,
  resolvePaperTitle,
  retryWorkspaceSource,
  subscribeToWorkspace,
} from "./api.js";
import {
  arxivYearFromPublishedAt,
  candidateForExactTitleNavigation,
  candidateForInternalNavigation,
  contextIdForArxiv,
  conferenceVenueLabel,
  conferenceYearForAppearance,
  loadPaperHistoryMaximum,
  loadRecentPapers,
  mergeRecentPapers,
  paperHistoryAvailability,
  paperHistoryPosition,
  paperHistoryState,
  paperIdFromSearch,
  paperWorkspaceUrl,
  publicationYearMonth,
  saveRecentPapers,
  savePaperHistoryMaximum,
  sortPaperRecords,
  workspaceIdFromSearch,
} from "./navigation.js";
import {
  beginPerformanceRun,
  completePerformanceRun,
  markCandidateResponse,
  markOrchestrationPlan,
  markSourceEvent,
  markWorkspaceCreated,
  markWorkspaceStarted,
  persistPerformanceRun,
} from "./performance.js";
import { sourceStatusCopy } from "./status-copy.js";
import {
  shouldShowAppearance,
} from "./journal-preference.js";
import {
  ArrowLeft,
  ArrowRight,
  ArrowSquareOut,
  ArrowsClockwise,
  BookOpenText,
  CalendarBlank,
  CaretDown,
  CaretRight,
  CheckCircle,
  CircleNotch,
  Database,
  DownloadSimple,
  FileText,
  GithubLogo,
  Graph,
  ImageSquare,
  MagnifyingGlass,
  Minus,
  Quotes,
  Robot,
  ShareNetwork,
  SidebarSimple,
  VideoCamera,
  X,
  XCircle,
} from "@phosphor-icons/react";

const sourceDefinitions = [
  { id: "arxiv", name: "Paper Record", detail: "Confirmed identity and bibliographic metadata" },
  { id: "hugging_face", name: "Hugging Face", detail: "Repository, models and datasets" },
  { id: "semantic_scholar", name: "Semantic Scholar", detail: "Citation snapshot" },
  { id: "openreview", name: "OpenReview", detail: "Publication and review record" },
  { id: "papers_with_code", name: "Papers with Code", detail: "Repository and publication candidates" },
  { id: "conference_catalog", name: "Conference Index", detail: "HF presentation and award metadata" },
  { id: "openalex", name: "OpenAlex", detail: "Citation and publication fallback" },
  { id: "conference_program", name: "Conference Program", detail: "Presentation and official media" },
  { id: "github_repository", name: "Repository Check", detail: "Independent repository verification" },
];

const internalCheckIds = new Set(["journal_catalog", "dblp", "crossref"]);

const sourceDefinitionMap = new Map(sourceDefinitions.map((source) => [source.id, source]));

const PaperReader = lazy(() => import("./PaperReader.jsx"));

const deferredSources = new Set([
  "openalex",
  "conference_program",
  "github_repository",
]);

function createSourceStates(active = false) {
  return sourceDefinitions.map((source) => ({
    ...source,
    status: active && source.id === "arxiv"
      ? "found"
      : active && !deferredSources.has(source.id)
        ? "loading"
        : "waiting",
    time: active && source.id === "arxiv"
      ? "Identity confirmed"
      : deferredSources.has(source.id)
        ? "Runs when applicable"
        : active
          ? "Starting…"
          : "Waiting for a paper",
  }));
}

function sourceDefinitionFor(id) {
  return sourceDefinitionMap.get(id) ?? {
    id,
    name: id.replaceAll("_", " ").replace(/\b\w/g, (value) => value.toUpperCase()),
    detail: "Research source",
  };
}

function buildResourceGroups(payloads, paper = {}, relatedPage = {}, relatedSort = "recommended", journalsEnabled = false) {
  const hfPayload = payloads.hugging_face ?? {};
  const hfPaperRecord = hfPayload.paper_record;
  const artifacts = reconcileArtifacts([
    ...(hfPayload.resources ?? []),
    ...(payloads.papers_with_code?.resources ?? []),
    ...(payloads.github_repository?.resources ?? []),
  ]);
  const confidenceOrder = { rejected: 0, cross_confirmed: 1, paper_linked: 2, pwc_official: 3, cross_indexed: 4, index_linked: 5, unverified: 6 };
  const codeArtifacts = artifacts
    .filter((item) => item.kind === "repository" || item.kind === "project_page")
    .sort((a, b) => (
      (confidenceOrder[a.metadata?.verification_state] ?? 3)
      - (confidenceOrder[b.metadata?.verification_state] ?? 3)
    ));
  const code = codeArtifacts
    .filter((item) => !["unverified", "rejected"].includes(item.metadata?.verification_state))
    .map((item) => ({
      icon: item.kind === "repository" ? "github" : "paper",
      name: item.kind === "repository" ? "GitHub" : "Project Page",
      detail: item.provider_id,
      status: item.metadata?.verification_state === "cross_confirmed"
        ? "Strong match"
        : item.metadata?.verification_state === "paper_linked"
          ? "Paper-linked"
        : item.metadata?.verification_state === "pwc_official"
          ? "PWC Official"
        : item.metadata?.verification_state === "cross_indexed"
          ? "Cross-indexed"
        : item.metadata?.source === "papers_with_code" && item.metadata?.is_official_claim === true
          ? "PWC-listed official"
        : item.metadata?.verification_state === "unverified"
          ? "Needs review"
          : "Indexed link",
      age: item.metadata?.reason ?? "Provider link",
      url: item.url,
    }));
  const relatedArtifacts = artifacts
    .filter((item) => (
      ["model", "dataset", "space"].includes(item.kind)
      && (item.kind !== "space" || item.metadata?.running === true)
    ))
    .sort((a, b) => relatedArtifactTrust(a) - relatedArtifactTrust(b));
  const relatedKindCounts = {};
  const relatedHfResources = relatedArtifacts
    .filter((item) => {
      const count = relatedKindCounts[item.kind] ?? 0;
      if (count >= 3) return false;
      relatedKindCounts[item.kind] = count + 1;
      return true;
    })
    .map((item) => ({
      icon: item.kind === "model" ? "model" : "data",
      name: item.kind === "dataset" ? "Hugging Face Dataset" : item.kind === "space" ? "Hugging Face Space" : "Hugging Face Model",
      detail: item.provider_id,
      status: "Related",
      age: item.metadata?.reason ?? "Cites this paper; not verified as official",
      url: item.url,
    }));
  const models = [
    ...(hfPaperRecord?.url ? [{
      icon: "paper",
      name: "Hugging Face Papers",
      detail: hfPaperRecord.provider_id ?? paper.arxiv_id ?? "Paper record",
      status: "Indexed",
      age: "The paper record exists on Hugging Face; linked artifacts are listed separately below.",
      url: hfPaperRecord.url,
    }] : []),
    ...relatedHfResources,
  ];
  const citation = payloads.semantic_scholar?.citation;
  const fallbackCitation = payloads.openalex?.citation_fallback;
  const citations = fallbackCitation ? [{
    icon: "semantic",
    name: "OpenAlex",
    detail: `${fallbackCitation.citation_count} citations`,
    status: "Connected",
    age: "Primary open citation index",
    url: fallbackCitation.url,
  }] : citation ? [{
    icon: "semantic",
    name: "Semantic Scholar",
    detail: `${citation.citation_count} citations · ${citation.reference_count} references · ${citation.influential_citation_count} influential`,
    status: "Available index",
    age: "OpenAlex could not be checked",
    url: citation.url,
  }] : [];
  if (fallbackCitation && citation) {
    citations.push({
      icon: "semantic",
      name: "Semantic Scholar",
      detail: `${citation.citation_count} citations · ${citation.reference_count} references · ${citation.influential_citation_count} influential`,
      status: "Cross-check",
      age: "Secondary citation index",
      url: citation.url,
    });
  }
  if (paper.title) {
    citations.push({
      icon: "semantic",
      name: "Google Scholar",
      detail: "Search this exact paper title",
      status: "Manual check",
      age: "Opens Google Scholar; Paperdex does not scrape or store its results",
      url: `https://scholar.google.com/scholar?q=${encodeURIComponent(`\"${paper.title}\"`)}`,
    });
  }
  const publicationAppearances = [
    ...(payloads.conference_program?.appearances ?? []),
    ...(payloads.openreview?.appearances ?? []),
    ...(payloads.conference_catalog?.appearances ?? []),
    ...(payloads.papers_with_code?.appearances ?? []),
    ...(payloads.dblp?.appearances ?? []),
    ...(payloads.openalex?.appearances ?? []),
    ...(payloads.crossref?.appearances ?? []),
    ...(payloads.journal_catalog?.appearances ?? []),
    ...(payloads.openreview?.review_records ?? []),
  ]
    .filter((item) => !["dblp", "openalex", "crossref"].includes(item.provider) && shouldShowAppearance(item, journalsEnabled))
    .sort((left, right) => appearanceTrust(left) - appearanceTrust(right));
  const seenPublicationUrls = new Set();
  const appearances = publicationAppearances
    .filter((item) => {
      const key = normalizedResourceUrl(item.url);
      if (!key || seenPublicationUrls.has(key)) return false;
      seenPublicationUrls.add(key);
      return true;
    })
    .map((item) => ({
      icon: item.provider === "openreview" ? "review" : item.venue_scope === "Journal" ? "journal" : "conference",
      name: item.provider === "openreview" ? "OpenReview record" : item.provider === "conference_program" ? "Official conference program" : item.provider === "conference_catalog" ? "HF conference index" : item.provider === "journal_catalog" ? "Journal record" : "Publication record",
      detail: item.venue,
      status: item.provider === "conference_program"
        ? "Verified"
        : item.provider === "openreview"
          ? (["accepted", "published"].includes(item.publication_status) ? "Verified" : "Review record")
          : formatPublicationStatus(item.publication_status),
      age: [formatVenueScope(item), formatPresentation(item), evidenceLabel(item)].filter(Boolean).join(" · ") || "Venue evidence",
      url: item.url,
    }));
  const media = (payloads.conference_program?.resources ?? [])
    .filter((item) => ["poster", "video"].includes(item.kind))
    .map((item) => ({
      icon: item.kind,
      name: item.kind === "poster" ? "Conference Poster" : item.provider_id || "Official paper video",
      detail: item.provider_id,
      status: item.metadata?.verification_state === "author_linked" ? "Author-linked" : "Verified",
      age: item.metadata?.reason ?? "Official conference media",
      url: item.url,
      thumbnail: item.kind === "poster" && item.metadata?.media_type === "image" ? item.url : null,
    }));
  const publicationSummary = derivePublicationSummary(payloads, paper, journalsEnabled);
  const relatedProviderLabel = relatedPage.provider === "semantic_scholar"
    ? "Semantic Scholar"
    : relatedPage.provider === "openalex"
      ? "OpenAlex"
      : relatedPage.provider === "combined"
        ? "OpenAlex + Semantic Scholar"
      : "a scholarly index";
  const relatedPapers = sortPaperRecords(relatedPage.items ?? [], relatedSort).map((item) => ({
    icon: "paper",
    name: item.title,
    detail: item.authors?.length
      ? `${item.authors.slice(0, 2).join(", ")}${item.authors.length > 2 ? " et al." : ""}`
      : "Authors unavailable",
    status: [item.year, item.venue].filter(Boolean).join(" · ") || "Related work",
    age: `${item.citation_count ?? 0} citations · ${(item.related_providers ?? []).map(providerName).join(" + ") || relatedProviderLabel}`,
    url: item.url,
    internalPaper: {
      arxivId: item.arxiv_id ?? item.external_ids?.ArXiv ?? null,
      title: item.title,
    },
  }));
  const relatedAvailability = relatedPage.unavailableProviders?.length
    ? ` ${relatedPage.unavailableProviders.map(providerName).join(" and ")} was unavailable, so this is not a cross-index result.`
    : "";
  const hfProviderTotal = Object.values(hfPayload.counts ?? {})
    .reduce((sum, count) => sum + Number(count || 0), 0);
  return [
    { id: "code", title: "Code & Project", resources: code, totalCount: code.length },
    {
      id: "models",
      title: "Models, Datasets & Demos",
      resources: models,
      totalCount: models.length,
      summary: hfProviderTotal > relatedHfResources.length
        ? `The HF paper record exists. Showing ${relatedHfResources.length} highest-ranked artifacts from ${hfProviderTotal.toLocaleString()} linked records; linked artifacts are not automatically official.`
        : "The HF paper record is shown separately from models, datasets, and Spaces linked to it.",
    },
    { id: "citations", title: "Citations", resources: citations },
    {
      id: "related",
      title: "Related Papers",
      resources: relatedPapers,
      totalCount: relatedPapers.length,
      summary: relatedPage.loaded
        ? `Up to five related works from ${relatedProviderLabel}. Independent rankings are merged and only arXiv papers that Paperdex can open are shown.${relatedAvailability}`
        : "Related works appear here as the scholarly indexes respond.",
    },
    {
      id: "review",
      title: "Publication & Review",
      resources: appearances,
      summary: publicationSummary.reviewLabel,
    },
    { id: "media", title: "Official Paper Media", resources: media },
  ];
}

function allAppearances(payloads, journalsEnabled = false) {
  return [
    ...(payloads.conference_program?.appearances ?? []),
    ...(payloads.openreview?.appearances ?? []),
    ...(payloads.conference_catalog?.appearances ?? []),
    ...(payloads.papers_with_code?.appearances ?? []),
    ...(payloads.dblp?.appearances ?? []),
    ...(payloads.openalex?.appearances ?? []),
    ...(payloads.crossref?.appearances ?? []),
    ...(payloads.journal_catalog?.appearances ?? []),
  ].filter((item) => shouldShowAppearance(item, journalsEnabled)).sort((left, right) => {
    const scopeRank = (item) => item.venue_scope === "Workshop" ? 1 : 0;
    const providerRank = (item) => ({ conference_program: 0, conference_catalog: 1, openreview: 2, journal_catalog: 2, papers_with_code: 3, crossref: 4, dblp: 5, openalex: 6 }[item.provider] ?? 8);
    return scopeRank(left) - scopeRank(right) || providerRank(left) - providerRank(right);
  });
}

function derivePublicationSummary(payloads, paper = {}, journalsEnabled = false) {
  const appearances = allAppearances(payloads, journalsEnabled);
  const appearance = mergePrimaryAppearance(appearances);
  const reviewRecords = (
    payloads.openreview?.review_records ?? payloads.openreview?.appearances ?? []
  ).filter((item) => shouldShowAppearance(item, journalsEnabled));
  const hasPublicReview = reviewRecords.length > 0;
  const publicReviewCount = reviewRecords[0]?.public_review_count ?? 0;
  const workType = payloads.openalex?.work_type;
  const technicalReport = workType === "report" || /technical report/i.test(`${paper.title ?? ""} ${paper.comment ?? ""}`);
  const publicationStatus = appearance?.publication_status
    ?? (technicalReport ? "technical_report" : "preprint");
  const conferenceMetadata = payloads.conference_catalog?.conference_metadata ?? [];
  const recognition = conferenceMetadata.find((item) => (
    item.award
    && appearance
    && item.year === appearance.conference_year
    && normalizedVenueKey(`${item.conference} ${item.year}`) === normalizedVenueKey(appearance.venue)
  ))?.award ?? null;
  const presentationTypes = appearance?.presentation_types?.length
    ? appearance.presentation_types
    : appearance?.presentation_type
      ? [appearance.presentation_type]
      : [];
  return {
    appearance,
    status: publicationStatus,
    statusLabel: formatPublicationStatus(publicationStatus),
    scopeLabel: formatVenueScope(appearance) || (technicalReport ? "Technical report" : "Not announced"),
    presentationLabel: formatPresentation(appearance) || "Not announced",
    presentationTypes,
    recognition,
    reviewShortLabel: publicReviewCount
      ? `${publicReviewCount} public review${publicReviewCount === 1 ? "" : "s"}`
      : hasPublicReview
        ? "Public record available"
      : appearance
        ? "Public reviews unavailable"
        : technicalReport
          ? "Not established"
          : "Not found",
    reviewLabel: publicReviewCount
      ? `OpenReview record with ${publicReviewCount} public review${publicReviewCount === 1 ? "" : "s"}`
      : hasPublicReview
        ? "OpenReview record available; review text availability is not verified"
      : appearance
        ? "Accepted publication verified; public review text is unavailable"
        : technicalReport
          ? "Peer-review status is not established for this technical report"
          : "No public review record was found",
  };
}

function mergePrimaryAppearance(appearances) {
  const primary = [...appearances].sort(
    (left, right) => appearanceTrust(left) - appearanceTrust(right),
  )[0] ?? null;
  if (!primary) return null;
  const primaryVenue = normalizedVenueKey(primary.venue);
  const presentations = new Set(
    primary.presentation_types?.length
      ? primary.presentation_types
      : primary.presentation_type
        ? [primary.presentation_type]
        : [],
  );
  appearances.forEach((item) => {
    const sameVenueId = primary.venue_id && item.venue_id
      && String(primary.venue_id).toLowerCase() === String(item.venue_id).toLowerCase();
    if (!sameVenueId && normalizedVenueKey(item.venue) !== primaryVenue) return;
    const values = item.presentation_types?.length
      ? item.presentation_types
      : item.presentation_type
        ? [item.presentation_type]
        : [];
    values.forEach((value) => presentations.add(value));
  });
  const presentationTypes = [...presentations];
  return {
    ...primary,
    presentation_types: presentationTypes,
    presentation_type: presentationTypes.join(" · ") || null,
  };
}

function appearanceTrust(appearance) {
  const evidence = appearance?.field_evidence?.venue?.[0]?.verification_state;
  if (evidence === "official_program" || evidence === "official_record") return 0;
  if (appearance?.provider === "conference_catalog") return 1;
  if (appearance?.provider === "openreview") return 2;
  if (appearance?.provider === "journal_catalog") return 2;
  if (appearance?.provider === "papers_with_code") return 3;
  if (appearance?.provider === "crossref") return 4;
  if (appearance?.provider === "dblp") return 5;
  if (appearance?.provider === "openalex") return 6;
  return 7;
}

function normalizedVenueKey(value) {
  return String(value ?? "")
    .toLowerCase()
    .replace(/^(accepted|published)\s+(by|at|to)\s+/, "")
    .replace(/\b(oral|poster|spotlight|highlight|regular)\b/g, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function evidenceLabel(appearance) {
  const evidence = appearance?.field_evidence?.venue?.[0];
  if (evidence?.verification_state === "official_program") return "Official program";
  if (evidence?.verification_state === "official_record") return "Official record";
  if (evidence?.verification_state === "conference_catalog_index") return "HF conference index";
  return "";
}

function formatPublicationStatus(value) {
  if (value === "published") return "Published";
  if (value === "accepted") return "Accepted";
  if (value === "technical_report") return "Technical report";
  if (value === "under_review") return "Under review";
  if (value === "rejected") return "Review record";
  return "Preprint";
}

function formatPresentation(appearance) {
  if (!appearance) return "";
  const values = appearance.presentation_types?.length
    ? appearance.presentation_types
    : appearance.presentation_type
      ? [appearance.presentation_type]
      : [];
  return [...new Set(values)].join(" · ");
}

function formatVenueScope(appearance) {
  if (!appearance) return "";
  return appearance.venue_scope ?? "";
}

function normalizedResourceUrl(value) {
  try {
    const url = new URL(value);
    url.hash = "";
    url.search = "";
    return `${url.protocol}//${url.host}${url.pathname.replace(/\/+$/, "")}`.toLowerCase();
  } catch {
    return String(value ?? "").trim().toLowerCase().replace(/\/+$/, "");
  }
}

function artifactTrust(item) {
  if (item.metadata?.verification_state === "rejected") return -1;
  if (item.metadata?.verification_state === "cross_confirmed") return 0;
  if (item.metadata?.verification_state === "paper_linked") return 1;
  if (item.metadata?.verification_state === "pwc_official") return 2;
  if (item.metadata?.source === "papers_with_code" && item.metadata?.is_official_claim === true) return 3;
  if (item.metadata?.source === "hugging_face" && item.metadata?.added_by !== "auto") return 4;
  if (item.metadata?.source === "hugging_face") return 5;
  return 6;
}

function relatedArtifactTrust(item) {
  if (item.metadata?.verification_state === "cross_indexed") return 0;
  if (item.metadata?.source === "papers_with_code") return 1;
  return 2;
}

function reconcileArtifacts(items) {
  const replacedProviderIds = new Set(
    items
      .filter((item) => ["cross_confirmed", "rejected"].includes(item.metadata?.verification_state))
      .flatMap((item) => item.metadata?.replaces_provider_ids ?? [])
      .map((providerId) => String(providerId).toLowerCase()),
  );
  const grouped = new Map();
  items.forEach((item) => {
    if (
      !["cross_confirmed", "rejected"].includes(item.metadata?.verification_state)
      && replacedProviderIds.has(String(item.provider_id ?? "").toLowerCase())
    ) return;
    const key = normalizedResourceUrl(item.url);
    if (!key) return;
    const current = grouped.get(key) ?? [];
    current.push(item);
    grouped.set(key, current);
  });
  return [...grouped.values()].map((matches) => {
    const ordered = [...matches].sort((a, b) => artifactTrust(a) - artifactTrust(b));
    const best = ordered[0];
    const sources = new Set(matches.map((item) => item.metadata?.source).filter(Boolean));
    const hasManualHfMatch = matches.some((item) => (
      item.metadata?.source === "hugging_face" && item.metadata?.added_by !== "auto"
    ));
    if (
      best.metadata?.verification_state !== "cross_confirmed"
      && sources.has("papers_with_code")
      && hasManualHfMatch
    ) {
      return {
        ...best,
        metadata: {
          ...best.metadata,
          verification_state: "cross_indexed",
          relationship: "cross_indexed_candidate",
          reason: "The same URL is linked by Papers with Code and Hugging Face; it remains an index-level match",
        },
      };
    }
    return best;
  });
}

function emptyResourceMessage(groupId, relatedProvider = "") {
  if (groupId === "code") return "No cross-checked or manually indexed repository or project page was found.";
  if (groupId === "models") return "No Hugging Face paper record or linked artifact was found.";
  if (groupId === "citations") return "No citation record was found in OpenAlex or Semantic Scholar.";
  if (groupId === "related") {
    const provider = relatedProvider === "semantic_scholar"
      ? "Semantic Scholar"
      : relatedProvider === "openalex"
        ? "OpenAlex"
        : "the connected indexes";
    return `No arXiv-navigable related papers were returned by ${provider}.`;
  }
  if (groupId === "media") return "No verified poster or paper video was found in the conference program.";
  return "No publication or public review record was found.";
}

function SourceIcon({ type, size = 22 }) {
  const props = { size, weight: "duotone", "aria-hidden": true };
  if (type === "github" || type === "github_repository") return <GithubLogo {...props} />;
  if (type === "model") return <Robot {...props} />;
  if (type === "data" || type === "pwc") return <Database {...props} />;
  if (type === "semantic" || type === "semantic_scholar" || type === "citations") return <Quotes {...props} />;
  if (type === "review" || type === "openreview") return <BookOpenText {...props} />;
  if (type === "conference" || type === "conference_program" || type === "journal" || type === "journal_catalog") return <BookOpenText {...props} />;
  if (type === "poster") return <ImageSquare {...props} />;
  if (type === "video") return <VideoCamera {...props} />;
  if (type === "crossref") return <ShareNetwork {...props} />;
  return <FileText {...props} />;
}

function StatusMark({ status }) {
  if (status === "found") return <CheckCircle className="status-icon verified" weight="fill" aria-label="Results found" />;
  if (status === "loading") return <CircleNotch className="status-icon loading" weight="bold" aria-label="Loading" />;
  if (status === "waiting") return <CircleNotch className="status-icon waiting" weight="regular" aria-label="Waiting" />;
  if (status === "skipped") return <Minus className="status-icon waiting" weight="bold" aria-label="Skipped" />;
  if (status === "empty") return <Minus className="status-icon empty" weight="bold" aria-label="No result" />;
  return <XCircle className="status-icon unavailable" weight="fill" aria-label="Failed" />;
}

function AppLogo() {
  return (
    <div className="app-logo" aria-label="Paperdex">
      <Graph size={24} weight="duotone" />
    </div>
  );
}

function formatDate(value) {
  if (!value) return "Date unavailable";
  return new Intl.DateTimeFormat("en", {
    day: "numeric",
    month: "short",
    year: "numeric",
  }).format(new Date(value));
}

function createCitationPageState() {
  return {
    items: [],
    next: 0,
    total: null,
    provider: "",
    availableTotals: {},
    checkedProviders: [],
    unavailableProviders: [],
    zeroVerified: false,
    cacheState: "",
    refreshError: "",
    loading: false,
    loaded: false,
    error: "",
  };
}

function createRelatedPageState() {
  return {
    items: [],
    provider: "",
    checkedProviders: [],
    unavailableProviders: [],
    cacheState: "",
    refreshError: "",
    loading: false,
    loaded: false,
    error: "",
  };
}

function providerName(provider) {
  if (provider === "openalex") return "OpenAlex";
  if (provider === "semantic_scholar") return "Semantic Scholar";
  return provider || "Unknown index";
}

export function App() {
  const [geminiConfigured, setGeminiConfigured] = useState(null);
  const [githubUsername, setGithubUsername] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    getIntegrationStatus({ signal: controller.signal })
      .then((status) => {
        if (controller.signal.aborted) return;
        setGeminiConfigured(status.gemini_configured);
        setGithubUsername(status.github_username ?? null);
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);
  const [deadlineZone, setDeadlineZone] = useState(loadDeadlineTimeZone);
  const timeZoneOptions = useMemo(deadlineTimeZones, []);
  const deadlineDisplayZone = deadlineZone === "auto" ? localTimeZone() : deadlineZone;
  const [activeTab, setActiveTab] = useState("overview");
  const [query, setQuery] = useState("");
  const [paper, setPaper] = useState(null);
  const [selectedCandidate, setSelectedCandidate] = useState(null);
  const [contextId, setContextId] = useState("");
  const [candidates, setCandidates] = useState([]);
  const [suggestions, setSuggestions] = useState([]);
  const [suggestionsLoading, setSuggestionsLoading] = useState(false);
  const [suggestionsChecked, setSuggestionsChecked] = useState(false);
  const [activeSuggestionIndex, setActiveSuggestionIndex] = useState(-1);
  const [activeCandidateIndex, setActiveCandidateIndex] = useState(-1);
  const [candidateMatchNotice, setCandidateMatchNotice] = useState("");
  const [searchState, setSearchState] = useState("idle");
  const [workspaceState, setWorkspaceState] = useState("idle");
  const [searchError, setSearchError] = useState("");
  const [sources, setSources] = useState(() => createSourceStates());
  const [sourcePayloads, setSourcePayloads] = useState({});
  const [citationPage, setCitationPage] = useState(createCitationPageState);
  const [relatedPage, setRelatedPage] = useState(createRelatedPageState);
  const [citationSort, setCitationSort] = useState("provider");
  const [relatedSort, setRelatedSort] = useState("recommended");
  const [deadlines, setDeadlines] = useState({ items: [], loading: true, error: "", cacheState: "" });
  const [recentPapers, setRecentPapers] = useState(() => loadRecentPapers());
  const [retryingSource, setRetryingSource] = useState("");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const streamCleanup = useRef(null);
  const retryCleanup = useRef(null);
  const relatedRequest = useRef(0);
  const performanceRun = useRef(null);
  const pendingSearchRun = useRef(null);
  const navigationRequest = useRef(0);
  const historyPosition = useRef(0);
  const historyMaximum = useRef(0);
  const [historyNavigation, setHistoryNavigation] = useState({
    canGoBack: false,
    canGoForward: false,
  });
  const [zoteroState, setZoteroState] = useState({ status: "idle", message: "" });

  useEffect(() => () => {
    streamCleanup.current?.();
    retryCleanup.current?.();
  }, []);

  useEffect(() => {
    let active = true;
    getConferenceDeadlines()
      .then((result) => {
        if (!active) return;
        setDeadlines({
          items: (result.deadlines ?? []).slice(0, 5),
          loading: false,
          error: "",
          cacheState: result.cache_state ?? "",
        });
      })
      .catch((error) => {
        if (active) setDeadlines({ items: [], loading: false, error: error.message, cacheState: "" });
      });
    return () => { active = false; };
  }, []);



  useEffect(() => {
    if (!contextId) return;
    void loadRelatedPapers();
  }, [contextId]);

  useEffect(() => {
    const initialPosition = paperHistoryPosition(window.history.state, 0);
    historyPosition.current = initialPosition;
    historyMaximum.current = loadPaperHistoryMaximum(window.sessionStorage, initialPosition);
    window.history.replaceState(
      paperHistoryState(
        window.history.state,
        paperIdFromSearch(window.location.search),
        initialPosition,
      ),
      "",
      window.location.href,
    );
    syncHistoryNavigation();
    const handleHistoryNavigation = (event) => {
      const nextPosition = paperHistoryPosition(event.state, 0);
      historyPosition.current = nextPosition;
      historyMaximum.current = Math.max(historyMaximum.current, nextPosition);
      savePaperHistoryMaximum(historyMaximum.current, window.sessionStorage);
      syncHistoryNavigation();
      const arxivId = paperIdFromSearch(window.location.search);
      const storedContextId = workspaceIdFromSearch(window.location.search);
      if (arxivId) void restoreWorkspace(arxivId);
      else if (storedContextId) void restoreWorkspace(storedContextId, { contextId: true });
      else resetWorkspaceView();
    };
    window.addEventListener("popstate", handleHistoryNavigation);
    const initialArxivId = paperIdFromSearch(window.location.search);
    const initialContextId = workspaceIdFromSearch(window.location.search);
    if (initialArxivId) void restoreWorkspace(initialArxivId);
    else if (initialContextId) void restoreWorkspace(initialContextId, { contextId: true });
    return () => window.removeEventListener("popstate", handleHistoryNavigation);
  }, []);

  useEffect(() => {
    const next = query.trim();
    if (
      next.length < 3
      || candidates.length > 0
      || searchState === "searching"
      || (paper?.title && next === paper.title)
    ) {
      setSuggestions([]);
      setSuggestionsLoading(false);
      setSuggestionsChecked(false);
      setActiveSuggestionIndex(-1);
      return undefined;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setSuggestionsLoading(true);
      try {
        const result = await getPaperSuggestions(next, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setSuggestions(result.suggestions ?? []);
        setSuggestionsChecked(true);
        setActiveSuggestionIndex(-1);
      } catch (error) {
        if (error.name !== "AbortError") {
          setSuggestions([]);
          setSuggestionsChecked(true);
        }
      } finally {
        if (!controller.signal.aborted) setSuggestionsLoading(false);
      }
    }, 300);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, candidates.length, searchState, paper?.title]);

  const resourceGroups = useMemo(
    () => buildResourceGroups(sourcePayloads, paper ?? {}, relatedPage, relatedSort),
    [sourcePayloads, paper, relatedPage, relatedSort],
  );
  const paperPdfUrl = paper?.pdf_url
    || (paper?.arxiv_id ? `https://arxiv.org/pdf/${paper.arxiv_id}` : "");
  const paperReaderUrl = contextId && paper?.arxiv_id
    ? getWorkspacePdfUrl(contextId)
    : paper?.pdf_url ?? "";
  const sortedCitationItems = useMemo(
    () => sortPaperRecords(citationPage.items, citationSort),
    [citationPage.items, citationSort],
  );
  const publication = useMemo(
    () => derivePublicationSummary(sourcePayloads, paper ?? {}),
    [sourcePayloads, paper],
  );
  const appearance = publication.appearance;
  const arxivYear = arxivYearFromPublishedAt(paper?.published_at);
  const conferenceYear = conferenceYearForAppearance(appearance);
  const conferenceVenue = conferenceVenueLabel(appearance);
  const finishedCount = useMemo(
    () => sources.filter((source) => ["found", "empty", "failed", "skipped"].includes(source.status)).length,
    [sources],
  );
  const foundCount = useMemo(
    () => sources.filter((source) => source.status === "found").length,
    [sources],
  );
  const issueCount = useMemo(
    () => sources.filter((source) => source.status === "failed").length,
    [sources],
  );

  function resetWorkspaceView() {
    navigationRequest.current += 1;
    streamCleanup.current?.();
    retryCleanup.current?.();
    setActiveTab("overview");
    setQuery("");
    setPaper(null);
    setSelectedCandidate(null);
    setContextId("");
    setCandidates([]);
    setSuggestions([]);
    setSuggestionsChecked(false);
    setSearchState("idle");
    setWorkspaceState("idle");
    setSearchError("");
    setSources(createSourceStates());
    setSourcePayloads({});
    setCitationPage(createCitationPageState());
    resetRelatedPapers();
    setZoteroState({ status: "idle", message: "" });
  }

  function rememberPaper(nextPaper) {
    setRecentPapers((current) => {
      const next = mergeRecentPapers(current, nextPaper);
      saveRecentPapers(next);
      return next;
    });
  }

  function syncHistoryNavigation() {
    setHistoryNavigation(
      paperHistoryAvailability(historyPosition.current, historyMaximum.current),
    );
  }

  function pushWorkspaceHistory(arxivId, nextContextId = "") {
    const nextPosition = historyPosition.current + 1;
    historyPosition.current = nextPosition;
    historyMaximum.current = nextPosition;
    savePaperHistoryMaximum(nextPosition, window.sessionStorage);
    window.history.pushState(
      paperHistoryState(window.history.state, arxivId, nextPosition),
      "",
      paperWorkspaceUrl(arxivId, nextContextId),
    );
    syncHistoryNavigation();
  }

  function goHome() {
    if (window.location.pathname !== "/" || window.location.search) {
      pushWorkspaceHistory("");
    }
    resetWorkspaceView();
  }

  function openRecentPaper(recentPaper) {
    const nextUrl = paperWorkspaceUrl(recentPaper.arxiv_id, recentPaper.context_id);
    if (`${window.location.pathname}${window.location.search}` !== nextUrl) {
      pushWorkspaceHistory(recentPaper.arxiv_id, recentPaper.context_id);
    }
    void restoreWorkspace(recentPaper.context_id || recentPaper.arxiv_id, {
      contextId: Boolean(recentPaper.context_id && !recentPaper.arxiv_id),
    });
  }

  function openRelatedPaper(relatedPaper) {
    setActiveTab("overview");
    setQuery(relatedPaper.title);
    void performSearch(relatedPaper.title, {
      arxivId: relatedPaper.arxivId,
      openExactCandidate: true,
    });
  }

  function finishWorkspaceOrchestration() {
    const measurement = completePerformanceRun(performanceRun.current);
      persistPerformanceRun(measurement);
    performanceRun.current = null;
    setWorkspaceState("complete");
    setSources((current) => current.map((source) => (
      source.status === "waiting"
        ? {
          ...source,
          status: "skipped",
          time: source.id === "github_repository"
            ? "Skipped · repository already linked"
            : "Not required after earlier checks",
        }
        : source
    )));
  }

  function failWorkspaceOrchestration(error, interruptedCopy) {
    const measurement = completePerformanceRun(performanceRun.current);
    persistPerformanceRun(measurement);
    performanceRun.current = null;
    setSearchError(error.message);
    setWorkspaceState("complete");
    setSources((current) => current.map((source) => (
      ["loading", "waiting"].includes(source.status)
        ? { ...source, status: "failed", time: interruptedCopy }
        : source
    )));
  }

  function startWorkspaceOrchestration(nextContextId, {
    refresh = false,
    interruptedCopy = "Live checks stopped · retry available",
  } = {}) {
    const subscribe = refresh ? refreshWorkspaceSources : subscribeToWorkspace;
    streamCleanup.current = subscribe(nextContextId, {
      onPlan: handleOrchestrationPlan,
      onSource: handleSourceEvent,
      onReady: () => setWorkspaceState("enriching"),
      onReconnecting: () => setSearchError("Live source connection interrupted. Reconnecting…"),
      onReconnected: () => setSearchError(""),
      onComplete: finishWorkspaceOrchestration,
      onError: (error) => failWorkspaceOrchestration(error, interruptedCopy),
    });
  }

  async function restoreWorkspace(reference, { contextId: isContextId = false } = {}) {
    const requestId = ++navigationRequest.current;
    streamCleanup.current?.();
    retryCleanup.current?.();
    setSearchError("");
    setWorkspaceState("connecting");
    try {
      const workspace = await getPaperWorkspace(
        isContextId ? reference : contextIdForArxiv(reference),
      );
      if (requestId !== navigationRequest.current) return;
      const restoredPaper = {
        ...workspace.paper,
        ...workspace.metadata,
        title: workspace.paper.title,
        arxiv_id: workspace.paper.arxiv_id,
        doi: workspace.paper.doi,
      };
      const storedSources = new Map(
        (workspace.sources ?? []).map((item) => [item.source, item]),
      );
      const restoredPayloads = Object.fromEntries(
        (workspace.sources ?? []).map((item) => [item.source, item.payload ?? {}]),
      );
      setPaper(restoredPaper);
      rememberPaper({ ...restoredPaper, context_id: workspace.paper.context_id });
      setSelectedCandidate(restoredPaper);
      setContextId(workspace.paper.context_id);
      setQuery(restoredPaper.title);
      setCandidates([]);
      setSuggestions([]);
      setSuggestionsChecked(false);
      setSearchState("idle");
      setSourcePayloads(restoredPayloads);
        setSources(sourceDefinitions.map((source) => {
        if (source.id === "arxiv") {
          const hasArxivMetadata = Boolean(
            workspace.metadata?.abstract || workspace.metadata?.pdf_url,
          );
          return {
            ...source,
            status: hasArxivMetadata ? "found" : "empty",
            time: hasArxivMetadata ? "Identity confirmed" : "Identity confirmed · details unavailable",
          };
        }
        const stored = storedSources.get(source.id);
        if (!stored) return { ...source, status: "skipped", time: "Not applicable" };
        const hasResult = stored.payload && Object.keys(stored.payload).length > 0;
        return {
          ...source,
          status: hasResult ? "found" : "empty",
          time: stored.expired ? "Saved result · refresh available" : "Saved result",
        };
      }));
      setCitationPage(createCitationPageState());
      resetRelatedPapers();
      setZoteroState({ status: "idle", message: "" });
      performanceRun.current = beginPerformanceRun(restoredPaper.title);
      markWorkspaceStarted(performanceRun.current);
      markWorkspaceCreated(performanceRun.current, workspace.paper.context_id);
      setWorkspaceState("connecting");
      startWorkspaceOrchestration(workspace.paper.context_id);
    } catch (error) {
      if (requestId !== navigationRequest.current) return;
      resetWorkspaceView();
      setSearchError(error.message);
    }
  }

  async function performSearch(value, { arxivId = null, openExactCandidate = false } = {}) {
    const next = value.trim();
    if (!next) return;
    const requestId = ++navigationRequest.current;
    setSearchState("searching");
    setSearchError("");
    setCandidates([]);
    setSuggestions([]);
    setSuggestionsChecked(false);
    setActiveSuggestionIndex(-1);
    setActiveCandidateIndex(-1);
    setCandidateMatchNotice("");
    pendingSearchRun.current = beginPerformanceRun(next);
    try {
      const result = await resolvePaperTitle(next, { arxivId });
      if (requestId !== navigationRequest.current) return;
      markCandidateResponse(pendingSearchRun.current, result.candidates.length);
      if (openExactCandidate) {
        const exactCandidate = candidateForInternalNavigation(result.candidates, arxivId)
          ?? candidateForExactTitleNavigation(result.candidates, next);
        if (exactCandidate) {
          setSearchState("idle");
          await chooseCandidate(exactCandidate);
          return;
        }
      }
      const exactCandidate = result.search_mode === "identifier" && result.candidates.length === 1
        ? result.candidates[0]
        : candidateForExactTitleNavigation(result.candidates, next);
      setCandidates(result.candidates);
      setActiveCandidateIndex(exactCandidate ? result.candidates.indexOf(exactCandidate) : -1);
      setCandidateMatchNotice(
        result.candidates.length && !exactCandidate
          ? result.search_mode === "keywords"
            ? "Results from titles and abstracts in AI, machine learning, and robotics. Select a paper to continue."
            : "Review the matching titles and select a paper to continue."
          : "",
      );
      setSearchState(result.candidates.length ? "choosing" : "idle");
      if (!result.candidates.length) setSearchError(
        result.search_mode === "identifier"
          ? "No paper was found for this arXiv identifier."
          : "No matching paper was found. Try a more specific phrase or paste an arXiv link.",
      );
    } catch (error) {
      if (requestId !== navigationRequest.current) return;
      markCandidateResponse(pendingSearchRun.current, 0);
      setSearchState("idle");
      setSearchError(error.message);
    }
  }

  function runSearch(event) {
    event.preventDefault();
    const next = query.trim();
    const exactSuggestion = candidateForExactTitleNavigation(suggestions, next);
    void performSearch(next, {
      arxivId: exactSuggestion?.arxiv_id ?? null,
    });
  }

  function chooseSuggestion(suggestion) {
    setQuery(suggestion.title);
    setSuggestions([]);
    setSuggestionsChecked(false);
    setActiveSuggestionIndex(-1);
    void performSearch(suggestion.title, {
      arxivId: suggestion.arxiv_id,
      openExactCandidate: true,
    });
  }

  async function chooseCandidate(candidate) {
    const requestId = ++navigationRequest.current;
    streamCleanup.current?.();
    retryCleanup.current?.();
    setSelectedCandidate(candidate);
    setContextId("");
    setPaper(candidate);
    setQuery(candidate.title);
    setCandidates([]);
    setSuggestions([]);
    setSuggestionsChecked(false);
    setActiveSuggestionIndex(-1);
    setActiveCandidateIndex(-1);
    setCandidateMatchNotice("");
    setSearchState("idle");
    setWorkspaceState("connecting");
    setSearchError("");
    setSourcePayloads({});
    setCitationPage(createCitationPageState());
    resetRelatedPapers();
    setZoteroState({ status: "idle", message: "" });
    setSources(createSourceStates(true));
    performanceRun.current = pendingSearchRun.current ?? beginPerformanceRun(candidate.title);
    pendingSearchRun.current = null;
    markWorkspaceStarted(performanceRun.current);
    try {
      const workspace = await createPaperWorkspace(candidate);
      if (requestId !== navigationRequest.current) return;
      const contextId = workspace.paper.context_id;
      markWorkspaceCreated(performanceRun.current, contextId);
      setContextId(contextId);
      setPaper((current) => ({ ...current, context_id: contextId }));
      rememberPaper({ ...candidate, context_id: contextId });
      const nextUrl = paperWorkspaceUrl(candidate.arxiv_id, contextId);
      if (`${window.location.pathname}${window.location.search}` !== nextUrl) {
        pushWorkspaceHistory(candidate.arxiv_id, contextId);
      }
      startWorkspaceOrchestration(contextId);
    } catch (error) {
      if (requestId !== navigationRequest.current) return;
      setSearchState("idle");
      setWorkspaceState("complete");
      setSearchError(error.message);
      setSources((current) => current.map((source) => (
        source.status === "loading" ? { ...source, status: "failed", time: "Could not check this source" } : source
      )));
    }
  }

  function handleCandidateKeyDown(event) {
    if (!candidates.length && !suggestions.length) return;
    if (!candidates.length) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setActiveSuggestionIndex((current) => (current + 1) % suggestions.length);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        setActiveSuggestionIndex((current) => (current <= 0 ? suggestions.length - 1 : current - 1));
      } else if (event.key === "Enter" && activeSuggestionIndex >= 0) {
        event.preventDefault();
        chooseSuggestion(suggestions[activeSuggestionIndex]);
      } else if (event.key === "Escape") {
        setSuggestions([]);
        setSuggestionsChecked(false);
        setActiveSuggestionIndex(-1);
      }
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActiveCandidateIndex((current) => (current + 1) % candidates.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActiveCandidateIndex((current) => (current <= 0 ? candidates.length - 1 : current - 1));
    } else if (event.key === "Enter" && activeCandidateIndex >= 0) {
      event.preventDefault();
      chooseCandidate(candidates[activeCandidateIndex]);
    } else if (event.key === "Escape") {
      setCandidates([]);
      setActiveCandidateIndex(-1);
    }
  }

  function handleSourceEvent(event) {
    markSourceEvent(performanceRun.current, event);
    const status = event.status === "started"
      ? "loading"
      : event.status === "succeeded"
        ? "found"
        : event.status === "empty"
          ? "empty"
          : "failed";
    const emptyLabel = event.source === "github_repository"
      ? "Not independently verified"
      : event.source === "conference_catalog"
        ? "No selected conference record found"
      : event.source === "conference_program"
        ? "No official program match"
      : event.source === "journal_catalog"
        ? "No additional TPAMI record"
        : event.source === "openreview"
          ? "No public review record"
          : "No result";
    const time = sourceStatusCopy(event, emptyLabel);
    setSources((current) => current.map((source) => (
      source.id === event.source ? { ...source, status, time } : source
    )));
    if (event.payload?.data) {
      setSourcePayloads((current) => ({
        ...current,
        [event.source]: event.payload.data,
      }));
    }
  }

  function handleOrchestrationPlan(plan) {
    markOrchestrationPlan(performanceRun.current, plan);
    const planned = [
      { source: "arxiv", enabled: true, mode: "scheduled", reason: "Paper identity confirmed" },
      ...(plan.sources ?? []).filter((item) => !internalCheckIds.has(item.source)),
    ];
    setSources((current) => {
      const existingById = new Map(current.map((source) => [source.id, source]));
      return planned.map((item) => {
        const definition = sourceDefinitionFor(item.source);
        const existing = existingById.get(item.source);
        if (item.source === "arxiv") {
          return {
            ...definition,
            status: "found",
            time: "Identity confirmed",
          };
        }
        if (!item.enabled) {
          return {
            ...definition,
            status: "skipped",
            time: item.reason || "Turned off",
          };
        }
        if (existing && ["found", "empty", "failed", "loading"].includes(existing.status)) {
          return { ...definition, status: existing.status, time: existing.time };
        }
        return {
          ...definition,
          status: item.mode === "conditional" ? "waiting" : "loading",
          time: item.reason || (item.mode === "conditional" ? "Runs when applicable" : "Scheduled"),
        };
      });
    });
  }

  function retrySource(source) {
    if (!contextId || retryingSource || source.id === "arxiv" || workspaceState !== "complete") return;
    retryCleanup.current?.();
    setRetryingSource(source.id);
    setSearchError("");
    setSources((current) => current.map((item) => (
      item.id === source.id
        ? { ...item, status: "loading", time: "Checking again…" }
        : item
    )));
    retryCleanup.current = retryWorkspaceSource(contextId, source.id, {
      onSource: handleSourceEvent,
      onComplete: () => {
        setRetryingSource("");
        setWorkspaceState("complete");
      },
      onError: (error) => {
        setRetryingSource("");
        setSources((current) => current.map((item) => (
          item.id === source.id
            ? { ...item, status: "failed", time: "Retry connection failed" }
            : item
        )));
        setSearchError(error.message);
      },
    });
  }

  function refreshWorkspace() {
    if (!contextId || workspaceState !== "complete") return;
    streamCleanup.current?.();
    retryCleanup.current?.();
    setRetryingSource("");
    setSearchError("");
    setWorkspaceState("connecting");
    setSources(createSourceStates(true));
    performanceRun.current = beginPerformanceRun(selectedCandidate?.title ?? paper?.title ?? "Workspace refresh");
    markWorkspaceStarted(performanceRun.current);
    markWorkspaceCreated(performanceRun.current, contextId);
    startWorkspaceOrchestration(contextId, {
      refresh: true,
      interruptedCopy: "Latest checks stopped · retry available",
    });
  }

  async function saveToZotero() {
    if (!contextId || zoteroState.status === "saving" || zoteroState.status === "saved") return;
    setZoteroState({ status: "saving", message: "Check Zotero if an authorization prompt appears." });
    try {
      const result = await exportWorkspaceToZotero(contextId);
      setZoteroState({
        status: "saved",
        message: result.message ?? "Saved to your Zotero library.",
      });
    } catch (error) {
      setZoteroState({
        status: "error",
        message: error.message,
      });
    }
  }

  async function loadCitations({ reset = false } = {}) {
    if (!contextId || citationPage.loading) return;
    const offset = reset ? 0 : citationPage.next;
    if (offset == null) return;
    const requestId = navigationRequest.current;
    setCitationPage((current) => ({ ...current, loading: true, error: "" }));
    try {
      const result = await getWorkspaceCitations(contextId, {
        offset,
        limit: 15,
        provider: reset ? "" : citationPage.provider,
      });
      if (requestId !== navigationRequest.current) return;
      setCitationPage((current) => ({
        items: reset ? result.citations : [...current.items, ...result.citations],
        next: result.next,
        total: Number.isInteger(result.total) ? result.total : current.total,
        provider: result.provider ?? current.provider,
        availableTotals: reset
          ? (result.available_totals ?? {})
          : current.availableTotals,
        checkedProviders: reset
          ? (result.checked_providers ?? [])
          : current.checkedProviders,
        unavailableProviders: reset
          ? (result.unavailable_providers ?? [])
          : current.unavailableProviders,
        zeroVerified: reset ? Boolean(result.zero_verified) : current.zeroVerified,
        cacheState: result.cache_state ?? current.cacheState,
        refreshError: result.refresh_error ?? "",
        loading: false,
        loaded: true,
        error: "",
      }));
    } catch (error) {
      if (requestId !== navigationRequest.current) return;
      setCitationPage((current) => ({
        ...current,
        loading: false,
        loaded: true,
        error: error.message,
      }));
    }
  }

  async function loadRelatedPapers({ force = false, order = relatedSort } = {}) {
    if (!contextId || (!force && (relatedPage.loading || relatedPage.loaded))) return;
    const requestId = ++relatedRequest.current;
    setRelatedPage((current) => ({ ...current, loading: true, error: "" }));
    try {
      const result = await getWorkspaceRelatedPapers(contextId, { limit: 5, order });
      if (requestId !== relatedRequest.current) return;
      setRelatedPage({
        items: result.related_papers ?? [],
        provider: result.provider ?? "openalex",
        checkedProviders: result.checked_providers ?? [],
        unavailableProviders: result.unavailable_providers ?? [],
        cacheState: result.cache_state ?? "",
        refreshError: result.refresh_error ?? "",
        loading: false,
        loaded: true,
        error: "",
      });
    } catch (error) {
      if (requestId !== relatedRequest.current) return;
      setRelatedPage((current) => ({
        ...current,
        loading: false,
        loaded: true,
        error: error.message,
      }));
    }
  }

  function resetRelatedPapers() {
    relatedRequest.current += 1;
    setRelatedPage(createRelatedPageState());
  }

  function selectWorkspaceView(id) {
    setActiveTab(id);
    if (id === "papers" && !citationPage.loaded && !citationPage.loading) {
      void loadCitations({ reset: true });
    }
  }

  return (
    <div className={`workspace-shell ${activeTab === "read" ? "reader-mode" : ""} research-layout ${sidebarCollapsed ? "sidebar-collapsed" : ""}`}>
      <aside className="sidebar" id="recent-papers-panel" aria-label="Recent papers" hidden={sidebarCollapsed}>
        <div className="brand-row">
          <button
            type="button"
            className="brand-lockup"
            onClick={goHome}
            aria-label="Go to Paperdex home"
            title="Go to home"
          >
            <AppLogo /><strong>Paperdex</strong>
          </button>
        </div>

        <nav className="primary-nav" aria-label="Workspace navigation">
          <p className="nav-label">Workspace</p>
          <button type="button" className={`nav-item ${!paper ? "active" : ""}`} onClick={goHome} aria-current={!paper ? "page" : undefined}><MagnifyingGlass size={20} /><span>Research home</span></button>
          {paper && <button type="button" className="nav-item active" onClick={() => document.querySelector(".paper-scroll")?.scrollTo({ top: 0, behavior: "smooth" })} aria-current="page"><FileText size={20} /><span>Current paper</span></button>}
        </nav>

        <div className="sidebar-divider" />
        <section className="saved-list">
          <p className="nav-label">Recent papers</p>
          {recentPapers.length ? (
            recentPapers.map((recentPaper) => (
              <button
                type="button"
                className={`paper-nav-item ${
                  (paper?.arxiv_id || paper?.context_id) === (recentPaper.arxiv_id || recentPaper.context_id)
                    ? "selected"
                    : ""
                }`}
                key={recentPaper.arxiv_id || recentPaper.context_id}
                onClick={() => openRecentPaper(recentPaper)}
                aria-current={
                  (paper?.arxiv_id || paper?.context_id) === (recentPaper.arxiv_id || recentPaper.context_id)
                    ? "page"
                    : undefined
                }
                title={recentPaper.title}
              >
                <FileText size={18} />
                <span>{recentPaper.title}</span>
              </button>
            ))
          ) : (
            <p className="sidebar-empty">No recent papers</p>
          )}
        </section>
        {githubUsername && (
          <a className="workspace-identity" href={`https://github.com/${encodeURIComponent(githubUsername)}`} target="_blank" rel="noreferrer">
            <GithubLogo size={22} aria-hidden="true" />
            <span><strong>{githubUsername}</strong><small>GitHub</small></span>
          </a>
        )}
      </aside>

      <main className="paper-column">
        <header className="topbar">
          <div className="topbar-primary">
            <button type="button" className="panel-toggle"
              aria-label={sidebarCollapsed ? "Show recent papers" : "Hide recent papers"}
              aria-controls="recent-papers-panel" aria-expanded={!sidebarCollapsed}
              onClick={() => setSidebarCollapsed((value) => !value)}
              title={sidebarCollapsed ? "Show recent papers" : "Hide recent papers"}>
              <SidebarSimple size={20} weight={sidebarCollapsed ? "regular" : "duotone"} />
            </button>
            <div className="history-controls" role="group" aria-label="Paper navigation history">
              <button
                type="button"
                className="icon-button quiet"
                aria-label="Go to previous Paper Context"
                title="Previous paper"
                disabled={!historyNavigation.canGoBack}
                onClick={() => window.history.back()}
              >
                <ArrowLeft size={18} />
              </button>
              <button
                type="button"
                className="icon-button quiet"
                aria-label="Go to next Paper Context"
                title="Next paper"
                disabled={!historyNavigation.canGoForward}
                onClick={() => window.history.forward()}
              >
                <ArrowRight size={18} />
              </button>
            </div>
            <div className="search-area">
            <form className="search-form" onSubmit={runSearch}>
              <button type="submit" className="search-submit" aria-label="Run paper search" disabled={searchState === "searching"}>
                {searchState === "searching" ? <CircleNotch className="loading" size={20} /> : <MagnifyingGlass size={20} />}
              </button>
              <input
                id="paper-search-input"
                aria-label="Paper title"
                role="combobox"
                aria-controls="paper-candidates"
                aria-expanded={candidates.length > 0 || suggestions.length > 0 || suggestionsChecked}
                aria-autocomplete="list"
                aria-activedescendant={
                  activeCandidateIndex >= 0
                    ? `paper-candidate-${activeCandidateIndex}`
                    : activeSuggestionIndex >= 0
                      ? `paper-suggestion-${activeSuggestionIndex}`
                      : undefined
                }
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value);
                  setCandidates([]);
                  setSuggestionsChecked(false);
                  setActiveCandidateIndex(-1);
                  setCandidateMatchNotice("");
                  setSearchError("");
                }}
                onKeyDown={handleCandidateKeyDown}
                placeholder="Title, keywords, or arXiv ID"
              />
              {query && <button type="button" className="clear-query" onClick={() => { setQuery(""); setCandidates([]); setSuggestions([]); setSuggestionsChecked(false); setActiveCandidateIndex(-1); setActiveSuggestionIndex(-1); setCandidateMatchNotice(""); setSearchError(""); }} aria-label="Clear search"><X size={16} /></button>}
            </form>
            {(candidates.length > 0 || suggestions.length > 0 || suggestionsLoading || suggestionsChecked || searchError) && (
              <div id="paper-candidates" className="candidate-popover" role="listbox" aria-label="Matching papers" aria-live="polite">
                {searchError && <p className="search-error">{searchError}</p>}
                {!candidates.length && suggestionsLoading && <p className="search-hint">Finding related paper titles…</p>}
                {!candidates.length && !suggestionsLoading && suggestionsChecked && !suggestions.length && !searchError && (
                  <p className="search-hint">No title suggestions found. Press Enter to search arXiv, or check the spelling.</p>
                )}
                {candidateMatchNotice && <p className="search-hint search-hint-caution">{candidateMatchNotice}</p>}
                {!candidates.length && suggestions.map((suggestion, index) => (
                  <button
                    id={`paper-suggestion-${index}`}
                    key={`${suggestion.title}-${index}`}
                    type="button"
                    role="option"
                    aria-selected={activeSuggestionIndex === index}
                    className={`candidate-row suggestion-row ${activeSuggestionIndex === index ? "active" : ""}`}
                    onMouseEnter={() => setActiveSuggestionIndex(index)}
                    onClick={() => chooseSuggestion(suggestion)}
                  >
                    <span><strong>{suggestion.title}</strong>{suggestion.hint && <small>{suggestion.hint}</small>}</span>
                    <span className="candidate-meta">
                      {publicationYearMonth(suggestion.publication_date) ?? "Date unavailable"}
                    </span>
                  </button>
                ))}
                {candidates.map((candidate, index) => (
                  <button
                    id={`paper-candidate-${index}`}
                    key={candidate.arxiv_id || candidate.openalex_id || candidate.doi || `${candidate.title}-${index}`}
                    type="button"
                    role="option"
                    aria-selected={activeCandidateIndex === index}
                    className={`candidate-row ${activeCandidateIndex === index ? "active" : ""}`}
                    onMouseEnter={() => setActiveCandidateIndex(index)}
                    onClick={() => chooseCandidate(candidate)}
                  >
                    <span><strong>{candidate.title}</strong><small>{candidate.authors.slice(0, 3).join(", ")}{candidate.authors.length > 3 ? " et al." : ""}</small></span>
                    <span className="candidate-meta">
                      {candidate.arxiv_id
                        ? `arXiv:${candidate.arxiv_id}`
                        : candidate.doi
                          ? "DOI publication"
                          : "Conference index"}
                      <small>{formatDate(candidate.published_at)}</small>
                    </span>
                  </button>
                ))}
              </div>
            )}
            </div>
          </div>
          <div className="topbar-actions">
            {paper && <button type="button" className="refresh-button workspace-refresh" onClick={refreshWorkspace} disabled={!contextId || workspaceState !== "complete"} aria-label="Refresh source checks"><ArrowsClockwise size={17} /><span>Refresh checks</span></button>}
            <IntegrationSettings />
            <ThemeToggle />
            {paper && paperPdfUrl && <a className="text-action" href={paperPdfUrl} target="_blank" rel="noreferrer"><FileText size={20} />Open PDF<ArrowSquareOut size={16} /></a>}
            {paper && (
              <button
                type="button"
                className={`save-button ${zoteroState.status === "saved" ? "is-saved" : ""}`}
                onClick={saveToZotero}
                disabled={!contextId || zoteroState.status === "saving" || zoteroState.status === "saved"}
                title={zoteroState.message || "Save this paper to the open Zotero desktop library"}
              >
                {zoteroState.status === "saving"
                  ? <CircleNotch className="loading" size={17} />
                  : zoteroState.status === "saved"
                    ? <CheckCircle size={17} weight="fill" />
                    : <DownloadSimple size={17} />}
                {zoteroState.status === "saving" ? "Saving…" : zoteroState.status === "saved" ? "Saved to Zotero" : "Save to Zotero"}
              </button>
            )}
            {paper && zoteroState.message && (
              <span className={`zotero-feedback ${zoteroState.status}`} role="status">{zoteroState.message}</span>
            )}
          </div>
        </header>

        <div className="paper-scroll"><div className="workspace-content">
          {!paper ? (
            <section className="empty-workspace" aria-labelledby="empty-title">
              <span className="empty-icon"><MagnifyingGlass size={30} weight="duotone" /></span>
              <p className="home-eyebrow">THE PAPERDEX WORKSPACE</p>
              <h1 id="empty-title">Your next paper.<br /><span>Everything connected.</span></h1>
              <span className="empty-intro">Go from a title or keyword to the paper, code, models and research around it. One focused workspace for papers indexed by arXiv.</span>
              <button type="button" className="primary-button home-search-action" onClick={() => document.getElementById("paper-search-input")?.focus()}><MagnifyingGlass size={18} />Find a paper</button>
              <ol className="empty-steps" aria-label="How Paperdex works">
                <li><strong>Search</strong><span>Enter a full title or useful keywords. Suggestions help you reach the exact name.</span></li>
                <li><strong>Confirm</strong><span>Select the intended arXiv record before any source is connected.</span></li>
                <li><strong>Explore</strong><span>Read the paper and review evidence-backed code, publication, citations, and related papers in one context.</span></li>
              </ol>
              <small className="empty-trust-note">Counts remain provider-specific; an indexed link is not presented as official without stronger evidence.</small>
              <div className="deadline-panel" aria-labelledby="deadline-title">
                <div className="deadline-head">
                  <span><CalendarBlank size={18} /><strong id="deadline-title">Upcoming AI deadlines</strong></span>
                  <small>Next 12 months</small>
                </div>
                <div className="deadline-settings">
                  <label htmlFor="deadline-timezone">Display time zone</label>
                  <select id="deadline-timezone" value={deadlineZone} onChange={(event) => {
                    setDeadlineZone(event.target.value);
                    saveDeadlineTimeZone(event.target.value);
                  }}>
                    <option value="auto">Local time ({localTimeZone()})</option>
                    {timeZoneOptions.map((zone) => <option key={zone} value={zone}>
                      {zone === "Asia/Seoul" ? "South Korea · Asia/Seoul" : zone.replaceAll("_", " ")}
                    </option>)}
                  </select>
                </div>
                {deadlines.loading && <p className="deadline-state"><CircleNotch className="loading" size={15} />Checking conference dates…</p>}
                {deadlines.error && <p className="deadline-state deadline-error">{deadlines.error}</p>}
                {!deadlines.loading && !deadlines.error && deadlines.items.length === 0 && (
                  <p className="deadline-state">No upcoming dates are currently listed or estimated for the next 12 months.</p>
                )}
                <ConferenceDeadlineList items={deadlines.items} timeZone={deadlineDisplayZone} />
                {deadlines.cacheState === "stale" && <small className="deadline-cache-note">Latest check failed. The last saved schedule is shown.</small>}
              </div>
            </section>
          ) : (
            <>
          <section className="paper-identity">
            <div className="publication-status">
              <span className={`preprint-pill status-${publication.status}`}>{publication.statusLabel}</span>
              <span>{paper.arxiv_id
                ? `arXiv year: ${arxivYear ?? "Unknown"} · submitted on ${formatDate(paper.published_at)}`
                : `Bibliographic record · published on ${formatDate(paper.published_at)}`}</span>
            <div className="identifier-row">
              {paper.arxiv_id && <a href={`https://arxiv.org/abs/${paper.arxiv_id}`} target="_blank" rel="noreferrer" className="identifier-chip"><FileText size={17} />arXiv: {paper.arxiv_id}<ArrowSquareOut size={14} /></a>}
              {paper.arxiv_id && <span className="identifier-chip">v{paper.arxiv_version ?? 1}</span>}
              {!paper.arxiv_id && paper.doi && <a href={`https://doi.org/${paper.doi}`} target="_blank" rel="noreferrer" className="identifier-chip"><FileText size={17} />DOI: {paper.doi}<ArrowSquareOut size={14} /></a>}
              {!paper.arxiv_id && paper.openalex_id && <a href={paper.openalex_id} target="_blank" rel="noreferrer" className="identifier-chip">OpenAlex record<ArrowSquareOut size={14} /></a>}
              {paper.arxiv_id && paper.primary_category ? (
                <a className="identifier-chip" href={`https://arxiv.org/list/${paper.primary_category}/recent`} target="_blank" rel="noreferrer">{paper.primary_category}</a>
              ) : paper.arxiv_id ? (
                <span className="identifier-chip">Category unavailable</span>
              ) : null}
            </div>
            </div>
            <h1>{paper.title}</h1>
            <p className="authors">
              {paper.authors?.length
                ? `${paper.authors.slice(0, 10).join(", ")}${paper.authors.length > 10 ? ` et al. (${paper.authors.length} authors)` : ""}`
                : "Authors unavailable"}
            </p>

            <dl className="conference-meta" aria-label="Publication information">
              <div><dt>Venue</dt><dd><span className={appearance ? "" : "under-review"}>{conferenceVenue || "Not announced"}</span></dd></div>
              <div><dt>{appearance?.venue_scope === "Journal" ? "Publication year" : "Conference year"}</dt><dd>{conferenceYear ?? "Not announced"}</dd></div>
              <div><dt>Scope</dt><dd>{publication.scopeLabel}</dd></div>
              <div><dt>Presentation</dt><dd className="presentation-badges">
                {publication.presentationTypes.length
                  ? publication.presentationTypes.map((value) => <span key={value}>{value}</span>)
                  : appearance?.venue_scope === "Journal" ? "Not applicable" : publication.presentationLabel}
              </dd></div>
              {publication.recognition && <div><dt>Recognition</dt><dd><span className="recognition-badge">{publication.recognition}</span></dd></div>}
              <div><dt>Review</dt><dd>{publication.reviewShortLabel}</dd></div>
            </dl>


          </section>

          <nav className="workspace-tabs" aria-label="Research workspace views">
            {workspaceViews.filter((view) => view.id !== "read" || paperPdfUrl || paper.abstract).map(({ id, label, icon: Icon }) => (
              <button type="button" key={id} data-view={id} aria-current={activeTab === id ? "page" : undefined} onClick={() => selectWorkspaceView(id)}><Icon size={18} />{label}</button>
            ))}
          </nav>
          <div className="workspace-section-heading">
            <div><h2>{workspaceViews.find((view) => view.id === activeTab)?.heading}</h2><p>{workspaceViews.find((view) => view.id === activeTab)?.description}</p></div>
            <span className={`workspace-check-state ${issueCount ? "has-issues" : ""}`} role="status">
              {workspaceState === "complete" ? <CheckCircle size={16} /> : <CircleNotch size={16} className="loading" />}
              {workspaceState === "complete" ? issueCount ? "Some sources unavailable" : "Source checks complete" : "Connecting sources…"}
            </span>
          </div>
          {activeTab === "overview" && <ResearchOverview groups={resourceGroups} relatedPage={relatedPage} sources={sources} onSelectView={selectWorkspaceView} onOpenPaper={openRelatedPaper} />}
          <div className={`research-groups view-${activeTab}`} hidden={activeTab === "overview" || activeTab === "read"}>
          {resourceGroups.map((group) => {
            const expanded = true;
            const citationSnapshotTotal = sourcePayloads.openalex?.citation_fallback?.citation_count
              ?? sourcePayloads.semantic_scholar?.citation?.citation_count
              ?? null;
            const citationProviderTotal = citationPage.total
              ?? citationSnapshotTotal
              ?? citationPage.items.length;
            const displayCount = group.id === "citations"
              ? citationPage.loaded ? citationProviderTotal : citationSnapshotTotal ?? "—"
              : group.id === "related"
                ? relatedPage.loading || (!relatedPage.loaded && contextId)
                  ? "…"
                  : relatedPage.error
                    ? "!"
                    : group.resources.length
              : group.totalCount > group.resources.length
                ? `${group.resources.length}/${group.totalCount}`
                : group.resources.length;
            return (
              <section className={`resource-group group-${group.id}`} key={group.id} hidden={!workspaceViews.find((view) => view.id === activeTab)?.groups.includes(group.id)}>
                <div className="group-heading"><h3>{group.title}</h3><span className="count-badge">{displayCount}</span></div>
                {expanded && contextId && (group.id === "related" || group.id === "citations") && (
                  <GeminiRecommendations key={`${contextId}-${group.id}`}
                    contextId={contextId} kind={group.id} onOpenPaper={openRelatedPaper}
                    geminiConfigured={geminiConfigured}
                    sortControl={group.id === "related" ? (
                      <label className="paper-control">
                        <span>Sort related papers</span>
                        <select value={relatedSort} onChange={(event) => {
                          const order = event.target.value;
                          setRelatedSort(order);
                          void loadRelatedPapers({ force: true, order });
                        }}>
                          <option value="recommended">Recommended</option>
                          <option value="latest">Latest</option>
                        </select>
                      </label>
                    ) : (
                      <label className="paper-control">
                        <span>Sort citing papers</span>
                        <select value={citationSort} onChange={(event) => setCitationSort(event.target.value)}>
                          <option value="provider">Provider order</option>
                          <option value="year_desc">Newest first</option>
                          <option value="year_asc">Oldest first</option>
                        </select>
                      </label>
                    )}
                  />
                )}
                {expanded && group.summary && <p className="resource-group-summary">{group.summary}</p>}
                {expanded && <div id={`resource-group-${group.id}`} className="resource-list">
                  {group.id === "citations" && (
                    <div className="citation-browser" aria-live="polite">
                      <div className="citation-browser-head">
                        <strong>Citing papers{citationPage.provider ? ` · ${citationPage.provider === "openalex" ? "OpenAlex" : "Semantic Scholar"}` : ""}</strong>
                        <span>{citationPage.items.length} of {citationProviderTotal}</span>
                      </div>
                      {citationPage.loaded && Object.keys(citationPage.availableTotals).length > 1 && (
                        <p className="citation-state">
                          Index coverage: {Object.entries(citationPage.availableTotals)
                            .map(([provider, total]) => `${provider === "openalex" ? "OpenAlex" : "Semantic Scholar"} ${Number(total).toLocaleString()}`)
                            .join(" · ")}. Paperdex uses the broader available index for this list.
                        </p>
                      )}
                      {citationPage.loaded && citationPage.unavailableProviders.length > 0 && (
                        <p className="citation-state citation-state-warning">
                          {citationPage.unavailableProviders.map(providerName).join(" and ")} could not be checked. The displayed count is not a cross-index verification.
                        </p>
                      )}
                      {citationPage.cacheState === "stale" && (
                        <p className="citation-state citation-state-warning">Latest check failed. Saved citation results are shown.</p>
                      )}
                      {sortedCitationItems.map((item) => (
                        <article className="citation-item" key={`${citationPage.provider}-${item.paper_id}`}>
                          <a href={item.url} target="_blank" rel="noreferrer">{item.title}<ArrowSquareOut size={13} /></a>
                          <p>{item.authors.slice(0, 2).join(", ") || "Authors unavailable"}{item.authors.length > 2 ? " et al." : ""}</p>
                          <div><span>{[item.year, item.venue].filter(Boolean).join(" · ") || "Publication details unavailable"}</span><span>{item.citation_count} citations{item.is_influential ? " · Influential" : ""}</span></div>
                        </article>
                      ))}
                      {citationPage.loading && <p className="citation-state"><CircleNotch className="loading" size={15} />Loading 15 citing papers…</p>}
                      {citationPage.error && <div className="citation-error"><span>{citationPage.error}</span><button type="button" onClick={() => loadCitations({ reset: citationPage.items.length === 0 })}>Retry</button></div>}
                      {!citationPage.loading && !citationPage.error && citationPage.loaded && citationPage.items.length === 0 && (
                        <p className="citation-state">
                          {citationPage.zeroVerified
                            ? `0 citing papers in ${citationPage.checkedProviders.map(providerName).join(" and ")} at the time of this check.`
                            : "No citing-paper records were returned by the available index. This is not verified as a global zero."}
                        </p>
                      )}
                      {citationPage.next != null && citationPage.loaded && !citationPage.loading && !citationPage.error && (
                        <button type="button" className="load-more" onClick={() => loadCitations()}>Show 15 more</button>
                      )}
                    </div>
                  )}
                  {group.id === "related" && relatedPage.loading && <p className="citation-state"><CircleNotch className="loading" size={15} />Loading related papers…</p>}
                  {group.id === "related" && relatedPage.cacheState === "stale" && (
                    <p className="citation-state citation-state-warning">Latest check failed. Saved related papers are shown.</p>
                  )}
                  {group.id === "related" && relatedPage.error && <div className="citation-error"><span>{relatedPage.error}</span><button type="button" onClick={() => loadRelatedPapers({ force: true })}>Retry</button></div>}
                  {paper
                    && group.resources.length === 0
                    && (group.id !== "related" || (relatedPage.loaded && !relatedPage.error))
                    && <p className="resource-empty">{emptyResourceMessage(group.id, relatedPage.provider)}</p>}
                  {group.resources.map((resource) => <ResourceEntry key={`${group.id}-${resource.detail}-${resource.url}`} resource={resource} onOpenPaper={openRelatedPaper} />)}
                </div>}
              </section>
            );
          })}
          </div>
          {activeTab === "read" && <section className="reading-workspace" aria-label="Read this paper">
            <details className="paper-abstract" open={!paperPdfUrl}>
              <summary>Abstract</summary>
              <p>{paper.abstract || "No abstract was returned by the available bibliographic sources."}</p>
            </details>
            {paperPdfUrl && <Suspense fallback={<div className="pdf-reader-module-loading" role="status"><CircleNotch className="loading" size={22} /><span>Preparing Paperdex Reader…</span></div>}>
              <PaperReader fileUrl={paperReaderUrl} externalUrl={paperPdfUrl} title={paper.title} />
            </Suspense>}
          </section>}
          <div className="workspace-supporting-info">
            <details className="workspace-verification" id="verification-details">
              <summary><span>Source verification</span><small>{finishedCount} / {sources.length} checks finished · {foundCount} with results</small></summary>
          <section className="orchestration-panel" aria-label="Resource orchestration status" aria-live="polite">
            <div className="orchestration-head">
              <strong>{workspaceState === "connecting"
                ? "Checking research sources in parallel…"
                : workspaceState === "enriching"
                  ? "Core context ready · enriching remaining sources…"
                  : issueCount
                    ? "Context ready with some source errors"
                    : "Research context is ready"}</strong>
              <div className="progress-label">
                <span>{finishedCount} / {sources.length} checks finished · {foundCount} with results</span>
                <div className="progress-track" role="progressbar" aria-label="Source checks completed" aria-valuemin="0" aria-valuemax={sources.length} aria-valuenow={finishedCount}>
                  <span style={{ width: `${finishedCount / sources.length * 100}%` }} />
                </div>
              </div>
            </div>
            <div className="source-grid">
              {sources.map((source) => (
                <div key={source.id} className={`source-status ${source.status}`}>
                  <SourceIcon type={source.id} size={18} />
                  <span><strong>{source.name}</strong><small>{source.time}</small></span>
                  {source.status === "failed" && source.id !== "arxiv" && workspaceState === "complete" ? (
                    <button
                      type="button"
                      className="source-retry"
                      onClick={() => retrySource(source)}
                      disabled={Boolean(retryingSource)}
                      aria-label={`Retry ${source.name}`}
                      title={`Retry only ${source.name}`}
                    >
                      <ArrowsClockwise size={15} />
                    </button>
                  ) : <StatusMark status={source.status} />}
                </div>
              ))}
            </div>
          </section>


            </details>
          </div>
            </>
          )}
        </div></div>
      </main>


    </div>
  );
}
