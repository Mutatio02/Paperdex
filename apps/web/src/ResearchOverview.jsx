import {
  ArrowSquareOut, BookOpenText, CheckCircle, CircleNotch, Database,
  FileText, GithubLogo, Graph, ImageSquare, Robot, VideoCamera,
} from "@phosphor-icons/react";

export const workspaceViews = [
  { id: "overview", label: "Overview", icon: Graph, groups: [], heading: "Explore this paper", description: "The resources and research connected to this work, in one place." },
  { id: "assets", label: "Code & Models", icon: GithubLogo, groups: ["code", "models", "media"], heading: "Build on the work", description: "Repositories, models, datasets and official media. Each connection keeps its evidence label." },
  { id: "papers", label: "Papers", icon: FileText, groups: ["related", "citations"], heading: "Follow the research", description: "Explore related work and citing papers, with optional Gemini selection." },
  { id: "reviews", label: "Reviews & Publication", icon: BookOpenText, groups: ["review"], heading: "Publication & public reviews", description: "Review records and publication evidence from the connected sources." },
  { id: "read", label: "Read paper", icon: BookOpenText, groups: [], heading: "Read the paper", description: "The original paper, with the research workspace one tab away." },
];

function EntryIcon({ resource }) {
  if (resource.thumbnail) return <img src={resource.thumbnail} alt="Conference poster preview" loading="lazy" />;
  const Icon = ({ github: GithubLogo, model: Robot, data: Database, review: BookOpenText, conference: BookOpenText, journal: BookOpenText, poster: ImageSquare, video: VideoCamera })[resource.icon] || FileText;
  return <Icon size={22} weight="duotone" />;
}

export function ResourceEntry({ resource, onOpenPaper }) {
  const artifact = ["github", "model", "data"].includes(resource.icon);
  const title = artifact && resource.detail ? resource.detail : resource.name;
  const subtitle = artifact ? resource.name : resource.detail;
  return (
    <article className={`research-entry ${resource.stateClass || ""}`}>
      <span className={`research-entry-icon ${resource.icon}`} aria-hidden="true"><EntryIcon resource={resource} /></span>
      <div className="research-entry-content">
        {resource.internalPaper
          ? <button type="button" className="research-entry-title" onClick={() => onOpenPaper(resource.internalPaper)}>{title}</button>
          : resource.url
            ? <a className="research-entry-title" href={resource.url} target="_blank" rel="noreferrer">{title}<ArrowSquareOut size={14} aria-hidden="true" /></a>
            : <strong className="research-entry-title">{title}</strong>}
        {subtitle && <p className="research-entry-subtitle">{subtitle}</p>}
        {resource.status && <span className="research-entry-evidence">{resource.status}</span>}
        {resource.age && <p className="research-entry-note" title={resource.age}>{resource.age}</p>}
      </div>
    </article>
  );
}

const sections = [
  { id: "code", title: "Code & projects", action: "View resources", view: "assets", icon: GithubLogo, sources: ["github_repository", "hugging_face", "papers_with_code"], empty: "No verified or indexed code repository was found for this paper." },
  { id: "models", title: "Models & datasets", action: "View resources", view: "assets", icon: Robot, sources: ["hugging_face"], empty: "No linked models, datasets or demos were found." },
  { id: "related", title: "Related research", action: "Explore papers", view: "papers", icon: Graph, sources: ["semantic_scholar", "openalex"], empty: "No related papers were returned by the available indexes." },
  { id: "review", title: "Publication & reviews", action: "View records", view: "reviews", icon: BookOpenText, sources: ["openreview", "conference_program", "conference_catalog", "journal_catalog"], empty: "No public review or publication record was found. Submission or review content may not be public." },
];

export default function ResearchOverview({ groups, relatedPage, sources, onSelectView, onOpenPaper }) {
  return (
    <div className="research-overview">
      {sections.map(({ id, title, action, view, icon: Icon, sources: providerIds, empty }) => {
        const group = groups.find((item) => item.id === id);
        const items = group?.resources || [];
        const artifacts = id === "models" ? items.filter((item) => item.name !== "Hugging Face Papers") : items;
        const candidates = id === "review" ? [...items].sort((a, b) => Number(b.icon === "review") - Number(a.icon === "review")) : artifacts.length ? artifacts : items;
        const previews = candidates.slice(0, 1);
        const checking = id === "related"
          ? relatedPage.loading || !relatedPage.loaded
          : sources.some((source) => providerIds.includes(source.id) && ["loading", "waiting"].includes(source.status));
        const unavailable = id === "related" ? Boolean(relatedPage.error) : sources.some((source) => providerIds.includes(source.id) && source.status === "failed");
        return (
          <section className={`research-preview preview-${id}`} key={id} aria-labelledby={`preview-${id}-title`}>
            <div className="research-preview-header"><span className="preview-category-icon"><Icon size={20} /></span><h3 id={`preview-${id}-title`}>{title}</h3></div>
            <div className="research-preview-body">
              {previews.map((resource) => <ResourceEntry key={`${resource.name}-${resource.url}`} resource={resource} onOpenPaper={onOpenPaper} />)}
              {previews.length === 0 && <div className="research-preview-empty">
                {checking ? <CircleNotch size={20} className="loading" /> : <Icon size={24} />}
                <strong>{checking ? "Finding connections…" : unavailable ? "Source temporarily unavailable" : "No linked resource found"}</strong>
                <p>{checking ? "Results appear as each source responds." : unavailable ? "Other connections remain available. Retry the source check below." : empty}</p>
              </div>}
            </div>
            <button type="button" className="research-preview-action" onClick={() => onSelectView(view)}>{action}{items.length > 1 && <span>{items.length} available</span>}</button>
          </section>
        );
      })}
      <div className="research-evidence-note"><CheckCircle size={18} /><p>Connections keep their source and evidence labels. A linked model or dataset is not automatically an official implementation.</p></div>
    </div>
  );
}
