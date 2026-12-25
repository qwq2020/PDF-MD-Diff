/**
 * 联动控制器：当前这本书、正文窗格、PDF 窗格三者的会话。
 *
 * 跟随：正文 → PDF 按页、页内逐行对齐（PDF 文字层的各行与正文逐字比对，见 core/line-align.ts；没有可用文字层的页按比例），
 * 基准线在视口距顶 35%（可调，并可在两窗格画出来）；双向联动时 PDF → 正文（可跨文件）。
 * 防回环：领跑方取最近有输入（滚轮、按键、指针）的窗格；程序滚动后对侧静默约 200 毫秒。
 * 手动翻 PDF 时 PDF 领跑，正文不再带动它（跟随暂停）；回到正文一有输入就恢复。
 */
import { EditorView } from "@codemirror/view";
import { FileSystemAdapter, MarkdownView, Notice, TFile, getLanguage, type App, type View, type WorkspaceLeaf } from "obsidian";
import { BaselineLine } from "./baseline-line";
import { pageAtOffset, segmentForPage, segmentForPageOrGap } from "./core/anchors";
import { fileForPage, printedLabel, suggestedPageRange } from "./core/book-index";
import { LineMap, type TextLayerProblem } from "./core/line-map";
import { markdownTargetForPdf, pdfTargetForMarkdown } from "./core/line-sync";
import { setCurrentPage, setMarkdownHit } from "./editor-ext";
import { PdfHighlighter, locateInSegment, selectionContext } from "./highlight";
import type { SelectionContext } from "./core/collation/compare";
import { locateSuspect, type SuspectLink } from "./core/link";
import { locateLink } from "./core/suspects";
import {
  clearReadingHighlight,
  editorViewOf,
  highlightReadingRange,
  markdownGeometry,
  markdownPointAt,
  modeOf,
  parsedOf,
  parsedText,
  readingHighlightVisible,
  scrollMarkdownTo,
  scrollerOf
} from "./markdown-pane";
import type { Parsed } from "./core/cm-sync";
import { PdfSuggestModal } from "./modals";
import { openBindDialog, openPagemarkDialog } from "./react-mount";
import { applyPagemarks, planPagemarks } from "./core/pagemarks";
import { findNote, Pairer, type Book, type BrokenLink } from "./pairing";
import { PdfMoveDetector } from "./core/pairing";
import { delay, leafPdfFile, PdfPane } from "./pdf-view";
import { buildRevisionRequest } from "./core/revision";
import { applySyncMode, syncModeOf, type PdfMdDiffSettings, type PracticeId, type ToolbarState } from "./settings";
import { LeaderTracker, QuietWindow, type PagePoint, type Side } from "./core/sync-math";
import { ToolbarHost } from "./toolbar-host";
import type { OutlineStatus, SyncMode, ToolbarStatus } from "./ui";
import { combineBookOutline, headingInBook, outlineFileContent, type BookOutline, type OutlineFileContent } from "./core/book-outline";
import { EMPTY_BOOK_STATE } from "./core/outline-view";
import { scrollOffsetToBaseline } from "./core/cm-sync";

export interface ControllerHost {
  app: App;
  settings: PdfMdDiffSettings;
  saveSettings(): Promise<void>;
  /** 打开本插件的设置页 */
  openSettings(): void;
  openLook(): void;
  /** 打开判字面板；这本书疑字清单里还没判的条数（没有清单时 null） */
  openSuspects(): void;
  suspectsLeft(): number | null;
  statusBar: HTMLElement;
}

type Disposer = () => void;

/** 库内路径的文件名部分（带 .md） */
function baseName(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

export class SyncController {
  readonly pairer: Pairer;
  readonly highlighter = new PdfHighlighter({ createDiv: (parent, cls) => parent.createDiv({ cls }) });
  readonly leader = new LeaderTracker();
  private readonly quiet: Record<Side, QuietWindow> = { markdown: new QuietWindow(), pdf: new QuietWindow() };
  book: Book | null = null;
  markdownLeaf: WorkspaceLeaf | null = null;
  pdf: PdfPane | null = null;
  /** 首次挂上一本书时（首次引导据此弹出） */
  onBookAttached: (() => void) | null = null;
  /** 「上手」练习做到了（逐字高亮成功、两边一起翻页） */
  onPractice: ((id: PracticeId) => void) | null = null;
  currentPage = 1;
  private currentPrinted: string | null = null;
  /** 阅读线处的标题在整本书目录 headings 里的序号，-1 = 还没到第一个标题（或当前文件不在书里） */
  private currentHeading = -1;
  /** 整本书目录的按文件缓存：文件文本没变就不重算标题与页码；当前文件用编辑器/阅读视图里的实时文本 */
  private outlineCache: {
    key: string;
    files: Map<string, { text: string; content: OutlineFileContent }>;
    built: { contents: OutlineFileContent[]; result: BookOutline } | null;
  } | null = null;
  readonly toolbar: ToolbarHost;
  private markdownDisposers: Disposer[] = [];
  /** 本次会话里提示过的配对问题，同一件事只提示一次 */
  private readonly offered = new Set<string>();
  private readonly moves = new PdfMoveDetector();
  private pdfDisposers: Disposer[] = [];
  /** 两个窗格各一条阅读线（设置「显示阅读线」） */
  private markdownLine: BaselineLine | null = null;
  private pdfLine: BaselineLine | null = null;
  private generation = 0;
  private markdownFrame: number | null = null;
  private pdfFrame: number | null = null;
  private selectionTimer: number | null = null;
  private suppressSelectionUntil = 0;
  private opening: Promise<PdfPane | null> | null = null;
  /** 两边监听挂在哪个视图上；标签里换了视图（打开过别的文件）要重挂 */
  private pdfView: View | null = null;
  private markdownBoundView: View | null = null;
  /** 正文标签里换成了非笔记（比如点开了 PDF）时先放下，记着它，换回笔记时接回来 */
  private setAsideLeaf: WorkspaceLeaf | null = null;
  /** 正在把 PDF 标签里冒出来的笔记放回正文标签（布局事件会连着来几次，只做一遍） */
  private placing: WorkspaceLeaf | null = null;
  /** 当前 PDF 窗格的文件路径（标签关掉后 view 里的 file 可能已清空，先记下） */
  private pdfPath: string | null = null;
  /** 用户本次会话里关掉的那份 PDF：再进这本书的笔记不自动开，等用户点「打开 PDF」或选双向、单向 */
  private closedPdf: string | null = null;
  /** 逐行对齐：PDF 各页文字层与正文各页段的对齐点（缓存） */
  readonly lines = new LineMap((page) => this.pdf?.pageLines(page) ?? Promise.resolve(null));
  private linesFrame: number | null = null;

  constructor(private readonly host: ControllerHost) {
    this.pairer = new Pairer(host.app);
    // 新读到一页文字层：先前用的是按页兜底，下一帧按逐行再对一次
    this.lines.onLoaded = () => {
      if (this.linesFrame !== null) return;
      this.linesFrame = window.requestAnimationFrame(() => {
        this.linesFrame = null;
        this.realign();
      });
    };
    this.lines.onProblem = (problem) => this.textLayerNotice(problem);
    this.toolbar = new ToolbarHost({
      state: () => host.settings.toolbar,
      saveState: (state: ToolbarState) => {
        host.settings.toolbar = state;
        void host.saveSettings();
      },
      leafFor: (dock) => (dock === "pdf" ? this.pdf?.leaf ?? null : this.markdownLeaf),
      reducedMotion: () => host.settings.reducedMotion,
      jump: (page) => void this.jumpToPage(page),
      jumpToHeading: (index) => void this.jumpToHeading(index),
      step: (delta) => void this.step(delta),
      zoom: (delta) => this.zoom(delta),
      setMode: (mode) => this.setMode(mode),
      setAutoOpen: (value) => {
        host.settings.autoOpen = value;
        void host.saveSettings();
        this.refreshStatus();
      },
      swapSide: () => void this.swapSide(),
      openPdf: () => void this.ensurePdf(),
      openSuspects: () => host.openSuspects(),
      rebind: () => this.chooseAndBind(),
      openSettings: () => host.openSettings(),
      openLook: () => host.openLook(),
      setOutline: (prefs) => {
        const settings = this.settings;
        if (prefs.showLevel !== undefined) settings.outlineShowLevel = prefs.showLevel;
        if (prefs.showPage !== undefined) settings.outlineShowPage = prefs.showPage;
        if (prefs.pinned !== undefined) settings.outlinePinned = prefs.pinned;
        void host.saveSettings();
        this.refreshStatus();
      },
      setOutlineBook: (state) => {
        if (!this.book) return;
        this.settings.outlineBooks[this.book.pdf.path] = state;
        void host.saveSettings();
        this.refreshStatus();
      }
    });
  }

  /** 暂停跟随：记在设置里，重启后照旧 */
  get paused(): boolean {
    return this.settings.paused;
  }

  set paused(value: boolean) {
    this.settings.paused = value;
    void this.host.saveSettings();
  }

  /** 联动方式：双向 / 单向（只有正文带 PDF）/ 暂停 */
  get mode(): SyncMode {
    return syncModeOf(this.settings);
  }

  setMode(mode: SyncMode): void {
    const wasPaused = this.paused;
    applySyncMode(this.settings, mode);
    void this.host.saveSettings();
    this.refreshStatus();
    if (wasPaused !== this.paused) this.refreshBaselines();
    // 选了双向或单向而 PDF 没开（比如刚关掉）：替用户开回来，开好后自己对齐一次
    if (mode !== "paused" && !this.pdf && this.book) void this.ensurePdf();
    else if (wasPaused && !this.paused) this.syncFromMarkdown(true);
  }

  get app(): App {
    return this.host.app;
  }

  get settings(): PdfMdDiffSettings {
    return this.host.settings;
  }

  get markdownView(): MarkdownView | null {
    const view = this.markdownLeaf?.view;
    return view instanceof MarkdownView ? view : null;
  }

  // ---------- 会话 ----------

  /** 活动窗格变了：正文窗格配到书就接管；PDF 窗格是本书的就接上 */
  async onActiveLeaf(leaf: WorkspaceLeaf | null): Promise<void> {
    if (!leaf) return;
    const generation = ++this.generation;
    // PDF 标签里换成了笔记：不当它是新的正文标签（那样会再开一份 PDF、原来的正文标签晾着），交给 notePlacedInPdfTab
    if (this.pdf && leaf === this.pdf.leaf && leaf.view !== this.pdfView && leaf.view instanceof MarkdownView) {
      void this.notePlacedInPdfTab(leaf);
      return;
    }
    if (leaf.view instanceof MarkdownView && leaf.view.file) {
      const file = leaf.view.file;
      const book = await this.pairer.book(file);
      if (generation !== this.generation) return;
      if (!book) {
        if (leaf === this.markdownLeaf) this.detachMarkdown();
        const { broken } = await this.pairer.diagnose(file);
        if (broken) this.offerMissing(file, broken);
        return;
      }
      await this.attachMarkdown(leaf, book);
      if (book.broken) this.offerFallback(file, book);
      return;
    }
    const pdfFile = leafPdfFile(leaf);
    if (pdfFile && this.book && pdfFile.path === this.book.pdf.path && (leaf !== this.pdf?.leaf || leaf.view !== this.pdfView)) this.attachPdf(leaf);
  }

  private async attachMarkdown(leaf: WorkspaceLeaf, book: Book): Promise<void> {
    const sameLeaf = leaf === this.markdownLeaf;
    this.book = book;
    this.markdownLeaf = leaf;
    this.setAsideLeaf = null;
    // 同一个标签换过视图（中间打开过 PDF 等别的类型）也要重挂：旧视图上的监听收不到滚动了
    if (!sameLeaf || leaf.view !== this.markdownBoundView || !this.markdownDisposers.length) this.bindMarkdown();
    const sameBook = this.app.workspace.getLeavesOfType("pdf").filter((candidate) => leafPdfFile(candidate)?.path === book.pdf.path);
    // 与正文同一组标签的 PDF 会被正文挡住，不能用（但也不关它：那是用户的标签）
    const usable = sameBook.filter((candidate) => candidate.parent !== leaf.parent);
    const existing = usable.find((candidate) => candidate.view.containerEl.isShown()) ?? usable[0];
    const reopen = !existing && sameBook.length > 0;
    if (existing && !existing.view.containerEl.isShown()) {
      // 在别的组里但不是当前标签：翻到前面（不抢焦点）
      await this.app.workspace.revealLeaf(existing);
      this.app.workspace.setActiveLeaf(leaf, { focus: false });
    }
    if (existing && (existing !== this.pdf?.leaf || existing.view !== this.pdfView)) this.attachPdf(existing);
    // 关掉 PDF 标签后焦点落回正文，这里可能先于 layout-change 发现
    if (!existing && this.pdf) {
      if (this.leafAlive(this.pdf.leaf)) this.detachPdf();
      else this.onPdfClosed();
    }
    this.toolbar.place();
    this.updateCurrentFromMarkdown();
    const closed = this.closedPdf === book.pdf.path;
    if (!this.pdf && (reopen || (this.settings.autoOpen && !closed))) await this.ensurePdf();
    this.refreshStatus();
    this.onBookAttached?.();
  }

  private bindMarkdown(): void {
    this.disposeMarkdown();
    const view = this.markdownView;
    if (!view) return;
    this.markdownBoundView = view;
    const root = view.contentEl;
    const onScroll = () => {
      if (this.markdownFrame !== null) return;
      this.markdownFrame = window.requestAnimationFrame(() => {
        this.markdownFrame = null;
        this.onMarkdownScroll();
      });
    };
    const onInput = () => this.leader.input("markdown");
    // 滚动事件不冒泡，但在祖先上用捕获能收到：源码、实时预览、阅读三种视图切换时不用重挂
    this.listen(this.markdownDisposers, root, "scroll", onScroll, true);
    for (const type of ["wheel", "pointerdown", "keydown", "touchstart"]) this.listen(this.markdownDisposers, root, type, onInput, true);
    // 在正文里点/选字：收掉 PDF 选字时打在正文上的高亮（接下来正文用自己的选区）
    this.listen(this.markdownDisposers, root, "pointerdown", () => this.clearMarkdownHit(), true);
    this.listen(this.markdownDisposers, root, "mouseup", () => this.scheduleSelection(), false);
    this.listen(this.markdownDisposers, root, "keyup", (event) => {
      if ((event as KeyboardEvent).shiftKey) this.scheduleSelection();
    }, false);
    this.markdownLine = new BaselineLine(view.containerEl, () => scrollerOf(view), () => this.ratioFor("markdown"), () => this.settings.baselineStyle, () => this.positionBaselines());
    this.refreshBaselines();
  }

  /** 按设置显示或收起两条阅读线，并按当前布局与样式重算；暂停跟随时两边不对齐，线也收起 */
  private refreshBaselines(): void {
    const show = this.settings.showBaseline && !!this.book && !this.paused;
    for (const line of [this.markdownLine, this.pdfLine]) {
      if (!line) continue;
      if (show) line.show();
      else line.hide();
    }
  }

  /** 任一窗格尺寸变了：两条线一起按新的重叠区间重算（只重算一边会错开） */
  private positionBaselines(): void {
    this.markdownLine?.position();
    this.pdfLine?.position();
  }

  /**
   * 某一侧实际用的基准线比例。两窗格上下有重叠时，取重叠区间里「设置的比例」处的同一屏幕高度，
   * 再折回各自滚动容器的比例：两边按同一条水平线对齐，画出的线也连成一条（两窗格顶部常常不齐，
   * 比如工具条停在正文顶部）。没有重叠（上下分栏）或量不到时，用设置值。
   */
  ratioFor(side: Side): number {
    const base = this.settings.baseline;
    const view = this.markdownView;
    const markdown = view ? scrollerOf(view) : null;
    const pdf = this.pdf?.container ?? null;
    if (!markdown || !pdf) return base;
    const a = markdown.getBoundingClientRect();
    const b = pdf.getBoundingClientRect();
    const top = Math.max(a.top, b.top);
    const bottom = Math.min(a.bottom, b.bottom);
    if (bottom - top < 40) return base;
    const own = side === "markdown" ? a : b;
    if (own.height <= 0) return base;
    const y = top + (bottom - top) * base;
    return Math.min(0.95, Math.max(0.05, (y - own.top) / own.height));
  }

  private attachPdf(leaf: WorkspaceLeaf): void {
    this.disposePdf();
    const pane = new PdfPane(leaf);
    this.pdf = pane;
    this.pdfView = leaf.view;
    this.lines.reset(pane.file?.path ?? null);
    const root = leaf.view.containerEl;
    const onScroll = () => {
      if (this.pdfFrame !== null) return;
      this.pdfFrame = window.requestAnimationFrame(() => {
        this.pdfFrame = null;
        this.onPdfScroll();
      });
    };
    const onInput = () => this.leader.input("pdf");
    this.listen(this.pdfDisposers, root, "scroll", onScroll, true);
    for (const type of ["wheel", "pointerdown", "keydown", "touchstart"]) this.listen(this.pdfDisposers, root, type, onInput, true);
    this.listen(this.pdfDisposers, root, "mouseup", () => window.setTimeout(() => void this.onPdfSelection(), 10), false);
    void pane.waitReady().then((ready) => {
      if (!ready || this.pdf !== pane) return;
      const bus = pane.viewer?.eventBus;
      if (bus) {
        const redraw = () => void this.highlighter.redraw();
        const status = () => this.refreshStatus();
        bus.on("textlayerrendered", redraw);
        bus.on("scalechanging", status);
        this.pdfDisposers.push(() => {
          bus.off("textlayerrendered", redraw);
          bus.off("scalechanging", status);
        });
      }
      // viewer 容器要等 PDF 加载好才量得到
      this.refreshBaselines();
      this.refreshStatus();
      this.prefetchLines(this.currentPage);
    });
    this.pdfLine = new BaselineLine(root, () => pane.container, () => this.ratioFor("pdf"), () => this.settings.baselineStyle, () => this.positionBaselines());
    this.pdfPath = pane.file?.path ?? null;
    if (this.pdfPath === this.closedPdf) this.closedPdf = null;
    // 关 PDF 时自动转的暂停：PDF 回来了（工具条按钮、命令、自己从文件列表打开都算），恢复原来的联动方式
    if (this.settings.pausedByClose) {
      this.settings.paused = false;
      this.settings.pausedByClose = false;
      void this.host.saveSettings();
    }
    this.refreshBaselines();
    this.toolbar.place();
    this.refreshStatus();
  }

  private listen(list: Disposer[], target: EventTarget, type: string, handler: (event: Event) => void, capture: boolean): void {
    target.addEventListener(type, handler, { capture, passive: true });
    list.push(() => target.removeEventListener(type, handler, { capture }));
  }

  private disposeMarkdown(): void {
    for (const dispose of this.markdownDisposers.splice(0)) dispose();
    this.markdownBoundView = null;
    this.markdownLine?.hide();
    this.markdownLine = null;
  }

  private disposePdf(): void {
    for (const dispose of this.pdfDisposers.splice(0)) dispose();
    this.pdfLine?.hide();
    this.pdfLine = null;
  }

  private detachMarkdown(): void {
    this.clearMarkdownHit();
    this.disposeMarkdown();
    this.setShade(null);
    this.markdownLeaf = null;
    this.book = null;
    this.outlineCache = null;
    this.currentHeading = -1;
    this.toolbar.hide();
    this.host.statusBar.hide();
  }

  private detachPdf(): void {
    this.disposePdf();
    this.highlighter.clear();
    this.pdf = null;
    this.pdfView = null;
    this.pdfPath = null;
  }

  /**
   * 用户关掉了 PDF 标签（插件自己换边时先 detachPdf 再关，不走这里）：
   * 转成暂停，并记下这本书本次会话里不再自动开；工具条换成「打开 PDF」按钮。
   */
  private onPdfClosed(): void {
    const path = this.pdfPath;
    this.detachPdf();
    this.closedPdf = path;
    if (!this.paused) {
      this.settings.paused = true;
      this.settings.pausedByClose = true;
      void this.host.saveSettings();
      this.refreshBaselines();
    }
    this.refreshStatus();
  }

  /**
   * PDF 标签里打开了笔记（在文件列表里点笔记时 PDF 正好是当前标签，Obsidian 就开在那里）。
   * 是这本书的笔记：放回正文标签打开，PDF 标签换回原来那份 PDF，再按正文对齐一次；
   * 别的笔记：照 Obsidian 的样子留在那里，这本书的 PDF 算关了。
   */
  private async notePlacedInPdfTab(leaf: WorkspaceLeaf): Promise<void> {
    if (this.placing === leaf) return;
    const file = leaf.view instanceof MarkdownView ? leaf.view.file : null;
    const markdownLeaf = this.markdownLeaf;
    const pdfPath = this.pdfPath;
    const book = this.book;
    if (!file || !book || !pdfPath || !markdownLeaf || markdownLeaf === leaf || !this.leafAlive(markdownLeaf)) {
      this.onPdfClosed();
      return;
    }
    this.placing = leaf;
    try {
      const owner = await this.pairer.book(file);
      const pdf = this.app.vault.getAbstractFileByPath(pdfPath);
      if (owner?.pdf.path !== book.pdf.path || !(pdf instanceof TFile)) {
        this.onPdfClosed();
        return;
      }
      await leaf.openFile(pdf, { active: false });
      await markdownLeaf.openFile(file, { active: true });
      await this.onActiveLeaf(markdownLeaf);
      const pane = this.pdf;
      if (pane && !this.paused && (await pane.waitReady())) this.syncFromMarkdown(true);
    } finally {
      this.placing = null;
    }
  }

  /**
   * 窗格关了、布局变了：检查两边是否还在。
   * 标签还在、里面的视图却换了（在这个标签里打开过别的文件再回来）也要处理：
   * 监听挂在当初的视图上，不重挂的话两边就不再跟随。
   */
  onLayoutChange(): void {
    if (this.pdf && !this.leafAlive(this.pdf.leaf)) {
      // 正文也一起没了（关整组、关窗口）不算用户关 PDF
      if (this.markdownLeaf && this.leafAlive(this.markdownLeaf)) this.onPdfClosed();
      else this.detachPdf();
    } else if (this.pdf && this.pdf.leaf.view !== this.pdfView) {
      const leaf = this.pdf.leaf;
      // 还是本书的 PDF（换过视图又回来）就重挂；换成了别的文件等于这本书的 PDF 关了
      if (this.book && leafPdfFile(leaf)?.path === this.book.pdf.path) this.attachPdf(leaf);
      else if (leaf.view instanceof MarkdownView && leaf.view.file) void this.notePlacedInPdfTab(leaf);
      else this.onPdfClosed();
    }
    // 本书的 PDF 又出现在某个标签里（在原标签里切回来、从文件列表打开，不一定成为当前标签）：接上
    if (!this.pdf && this.book && this.markdownLeaf) {
      const book = this.book;
      const markdownParent = this.markdownLeaf.parent;
      const candidates = this.app.workspace.getLeavesOfType("pdf").filter((candidate) => leafPdfFile(candidate)?.path === book.pdf.path && candidate.parent !== markdownParent);
      const back = candidates.find((candidate) => candidate.view.containerEl.isShown()) ?? candidates[0];
      if (back) this.attachPdf(back);
    }
    if (this.markdownLeaf && !this.leafAlive(this.markdownLeaf)) this.detachMarkdown();
    else if (this.markdownLeaf && this.markdownLeaf.view !== this.markdownBoundView) {
      // 正文标签里换成了别的视图：还是笔记就按新视图重新认书、重挂，不是笔记就先放下、记着这个标签
      if (this.markdownLeaf.view instanceof MarkdownView) void this.onActiveLeaf(this.markdownLeaf);
      else {
        this.setAsideLeaf = this.markdownLeaf;
        this.detachMarkdown();
      }
    } else if (this.markdownLeaf && this.book) this.toolbar.place();
    else if (!this.markdownLeaf && this.setAsideLeaf) {
      // 放下的那个标签又换回笔记（它本来就是当前标签，不会再来「当前标签变了」的通知）：接回来
      const leaf = this.setAsideLeaf;
      if (!this.leafAlive(leaf)) this.setAsideLeaf = null;
      else if (leaf.view instanceof MarkdownView) {
        this.setAsideLeaf = null;
        void this.onActiveLeaf(leaf);
      }
    }
    // 切换阅读 / 编辑视图、拖动分栏都会触发：滚动容器可能换了，线要重量
    this.refreshBaselines();
  }

  private leafAlive(leaf: WorkspaceLeaf): boolean {
    let alive = false;
    this.app.workspace.iterateAllLeaves((candidate) => {
      if (candidate === leaf) alive = true;
    });
    return alive;
  }

  /** 书的文件改了：重读索引（锚点可能变了） */
  async onFileChanged(file: TFile): Promise<void> {
    if (!this.book || !this.markdownView?.file) return;
    // PDF 本身换了（比如覆盖成文字层副本）：文字层重读
    if (file.path === this.book.pdf.path && file.path === this.pdf?.file?.path) this.lines.clear();
    if (file.path === this.book.pdf.path || this.book.members.some((member) => member.path === file.path) || file.path.endsWith("book.json")) {
      const book = await this.pairer.book(this.markdownView.file);
      if (book) this.book = book;
      this.refreshStatus();
    }
  }

  dispose(): void {
    this.clearMarkdownHit();
    this.disposeMarkdown();
    this.disposePdf();
    this.setShade(null);
    this.highlighter.clear();
    this.toolbar.detach();
  }

  // ---------- 打开 PDF ----------

  /** 本书的 PDF 窗格：没开就在正文旁边开（按设置放左或右） */
  async ensurePdf(): Promise<PdfPane | null> {
    if (this.pdf && this.leafAlive(this.pdf.leaf)) return this.pdf;
    if (this.opening) return this.opening;
    this.opening = this.openPdf().finally(() => {
      this.opening = null;
    });
    return this.opening;
  }

  private async openPdf(): Promise<PdfPane | null> {
    const book = this.book;
    const markdownLeaf = this.markdownLeaf;
    if (!book || !markdownLeaf) return null;
    const existing = this.app.workspace.getLeavesOfType("pdf")
      .find((candidate) => leafPdfFile(candidate)?.path === book.pdf.path && candidate.parent !== markdownLeaf.parent);
    const leaf = existing ?? this.app.workspace.createLeafBySplit(markdownLeaf, "vertical", this.settings.pdfSide === "left");
    if (!existing) await leaf.openFile(book.pdf, { active: false });
    this.attachPdf(leaf);
    const pane = this.pdf;
    if (!pane || !(await pane.waitReady())) return pane;
    // 刚打开：按正文当前位置对齐一次
    this.syncFromMarkdown(true);
    return pane;
  }

  async swapSide(): Promise<void> {
    this.settings.pdfSide = this.settings.pdfSide === "left" ? "right" : "left";
    await this.host.saveSettings();
    const pane = this.pdf;
    if (!pane || !this.markdownLeaf) {
      this.refreshStatus();
      return;
    }
    const point = pane.pointAtBaseline(this.ratioFor("pdf"));
    this.detachPdf();
    pane.leaf.detach();
    const fresh = await this.ensurePdf();
    if (fresh && point) {
      await fresh.waitReady();
      await delay(100);
      this.quiet.pdf.hold(this.settings.quietMs);
      fresh.scrollTo(point, this.ratioFor("pdf"));
    }
    this.refreshStatus();
  }

  // ---------- 跟随 ----------

  private onMarkdownScroll(): void {
    // 程序滚动（跳页、翻页、PDF 带正文）期间不改当前页：跳到的那一页可能不在基准线上（页段很短、贴着文件末尾）
    if (this.quiet.markdown.quiet) return;
    this.updateCurrentFromMarkdown();
    if (this.paused || this.leader.leader !== "markdown") return;
    this.syncFromMarkdown(false);
  }

  /** 正文 → PDF：逐行对齐得出 PDF 该滚到的高度；对不上（或关了页内对齐）就按页 */
  syncFromMarkdown(force: boolean): void {
    const view = this.markdownView;
    const pane = this.pdf;
    if (!view || !pane?.ready || (this.paused && !force)) return;
    const ratio = this.ratioFor("markdown");
    const point = markdownPointAt(view, ratio);
    if (!point) return;
    this.quiet.pdf.hold(this.settings.quietMs);
    if (this.settings.proportional) {
      const geometry = markdownGeometry(view);
      const target = geometry ? pdfTargetForMarkdown(this.lines.pointsNearOffset(parsedOf(view), point.offset), geometry.baseline(ratio), (offset) => geometry.heightAt(offset), pane.heights()) : null;
      if (target !== null) {
        pane.scrollToHeight(target, this.ratioFor("pdf"));
        return;
      }
    }
    pane.scrollTo({ page: point.page, fraction: this.settings.proportional ? point.fraction : 0 }, this.ratioFor("pdf"));
  }

  private onPdfScroll(): void {
    const pane = this.pdf;
    if (!pane) return;
    const point = pane.pointAtBaseline(this.ratioFor("pdf"));
    this.refreshStatus(point?.page);
    if (point) this.prefetchLines(point.page);
    if (!point || this.quiet.pdf.quiet || this.paused || this.leader.leader !== "pdf" || !this.settings.bidirectional) return;
    void this.followPdf(this.settings.proportional ? point : { page: point.page, fraction: 0 });
  }

  /** PDF → 正文：该页在别的文件就先打开那个文件 */
  private async followPdf(point: PagePoint): Promise<void> {
    const book = this.book;
    const leaf = this.markdownLeaf;
    if (!book || !leaf) return;
    const target = fileForPage(book.index, point.page, this.markdownView?.file?.path ?? null);
    const view = this.markdownView;
    if (target && view?.file && target.path !== view.file.path) {
      const file = this.app.vault.getAbstractFileByPath(target.path);
      if (!(file instanceof TFile)) return;
      this.quiet.markdown.hold(this.settings.quietMs * 3);
      await leaf.openFile(file, { active: false });
      await delay(60);
    }
    const current = this.markdownView;
    if (!current) return;
    this.quiet.markdown.hold(this.settings.quietMs);
    if (this.followPdfByLines(current, point.page) || scrollMarkdownTo(current, point, this.ratioFor("markdown"))) {
      // CodeMirror 对没量过的行用估计高度，滚过去后再校一次
      window.requestAnimationFrame(() => {
        this.quiet.markdown.hold(this.settings.quietMs);
        const latest = this.markdownView;
        if (latest && !this.followPdfByLines(latest, point.page)) scrollMarkdownTo(latest, point, this.ratioFor("markdown"));
        this.updateCurrentFromMarkdown();
      });
    }
  }

  /** PDF → 正文的逐行对齐：PDF 基准线处的高度换成正文的阅读高度并滚过去；对不上或关了页内对齐返回 false */
  private followPdfByLines(view: MarkdownView, page: number): boolean {
    const pane = this.pdf;
    if (!this.settings.proportional || !pane) return false;
    const geometry = markdownGeometry(view);
    const height = pane.baselineHeight(this.ratioFor("pdf"));
    if (!geometry || height === null) return false;
    const target = markdownTargetForPdf(this.lines.pointsNearPage(parsedOf(view), page), height, (offset) => geometry.heightAt(offset), pane.heights());
    if (target === null) return false;
    geometry.scrollTo(target, this.ratioFor("markdown"));
    return true;
  }

  /** 新读到文字层后再对一次：谁领跑就按谁对（用户正在滚的那边不动） */
  private realign(): void {
    if (this.paused || !this.settings.proportional || !this.pdf?.ready || !this.markdownView) return;
    if (this.leader.leader === "markdown") {
      if (!this.quiet.markdown.quiet) this.syncFromMarkdown(false);
      return;
    }
    if (!this.settings.bidirectional || this.quiet.pdf.quiet) return;
    const point = this.pdf.pointAtBaseline(this.ratioFor("pdf"));
    if (!point) return;
    this.quiet.markdown.hold(this.settings.quietMs);
    this.followPdfByLines(this.markdownView, point.page);
  }

  /** 预读当前页前后几页的文字层 */
  private prefetchLines(page: number): void {
    if (!this.pdf?.ready || !this.settings.proportional) return;
    this.lines.prefetch([page, page + 1, page - 1, page + 2, page - 2]);
  }

  /** 这份 PDF 没有可用的文字层：只能按页跟随。每份 PDF 只提示一次（记进设置） */
  private textLayerNotice(problem: TextLayerProblem): void {
    const path = this.pdf?.file?.path;
    if (!path || this.settings.textLayerNoticed.includes(path)) return;
    this.settings.textLayerNoticed = [...this.settings.textLayerNoticed, path];
    void this.host.saveSettings();
    const name = this.pdf?.file?.name ?? path;
    if (problem === "vertical") {
      new Notice(`「${name}」是竖排，页内不能逐行对齐，只能按页跟随。`, 12000);
      return;
    }
    const why = problem === "none" ? "没有文字层" : "的文字层与正文对不上（可能是乱码）";
    new Notice(`「${name}」${why}，只能按页跟随。用 pdf-book2md 做一份文字层副本后，就能逐行对齐。`, 12000);
  }

  /** 正文基准线处的页 → 当前页、底色、状态 */
  private updateCurrentFromMarkdown(): void {
    const view = this.markdownView;
    if (!view) return;
    const point = markdownPointAt(view, this.ratioFor("markdown"));
    if (point) {
      if (point.page !== this.currentPage) this.prefetchLines(point.page);
      this.currentPage = point.page;
      this.currentPrinted = point.printed;
      this.currentHeading = this.headingAt(view, point.offset);
    }
    this.setShade(this.settings.shadeStyle !== "off" && point ? point.page : null);
    this.refreshStatus();
  }

  /** 整本书目录里的文件顺序：00-可跳转目录（索引笔记）排最前，其余按 book.json / 文件名排好的顺序 */
  private outlinePaths(book: Book): string[] {
    const paths = book.index.files.map((file) => file.path);
    const index = paths.findIndex((path) => baseName(path).startsWith("00-"));
    if (index > 0) paths.unshift(...paths.splice(index, 1));
    return paths;
  }

  /** 整本书目录：按文件缓存标题与页码，当前文件用编辑器/阅读视图里的实时文本 */
  private bookOutline(): BookOutline | null {
    const book = this.book;
    if (!book) return null;
    const paths = this.outlinePaths(book);
    const key = [book.pdf.path, String(book.index.printedPageOffset ?? ""), ...paths].join("\u001f");
    if (!this.outlineCache || this.outlineCache.key !== key) this.outlineCache = { key, files: new Map(), built: null };
    const cache = this.outlineCache;
    const view = this.markdownView;
    const currentPath = view?.file?.path ?? null;
    const liveText = view && currentPath ? (modeOf(view) === "preview" ? view.data : view.editor.getValue()) : null;
    const index = book.index;
    const printed = (page: number, fromAnchor: string | null) => printedLabel(index, page, fromAnchor);
    const contents = paths.map((path) => {
      const text = path === currentPath && liveText !== null ? liveText : book.texts.get(path) ?? "";
      const hit = cache.files.get(path);
      if (hit && hit.text === text) return hit.content;
      const content = outlineFileContent({ path, name: baseName(path), text }, printed);
      cache.files.set(path, { text, content });
      return content;
    });
    if (cache.built && cache.built.contents.length === contents.length && cache.built.contents.every((content, at) => content === contents[at])) {
      return cache.built.result;
    }
    const result = combineBookOutline(contents);
    cache.built = { contents, result };
    return result;
  }

  /** offset 所在的标题（之前最近的一个）在整本书目录里的序号；顺手刷新当前文件的标题表 */
  private headingAt(view: MarkdownView, offset: number): number {
    const path = view.file?.path;
    const outline = this.bookOutline();
    if (!path || !outline) return -1;
    return headingInBook(outline, path, offset);
  }

  private setShade(page: number | null): void {
    const view = this.markdownView;
    if (!view || modeOf(view) === "preview") return;
    const cm = editorViewOf(view);
    cm?.dispatch({ effects: setCurrentPage.of(page) });
  }

  // ---------- 跳页、翻页 ----------

  /**
   * 翻页、跳标题、选字高亮、点疑字链接这类顺手的动作要用的 PDF：
   * 用户这次关掉了本书的 PDF 就不替他开（只动正文），等他点「打开 PDF」或选双向、单向。
   */
  private async followingPdf(): Promise<PdfPane | null> {
    if (!this.pdf && this.book && this.closedPdf === this.book.pdf.path) return null;
    return this.ensurePdf();
  }

  async jumpToPage(page: number, fraction = 0, atBaseline = fraction !== 0, stayInFile = false): Promise<void> {
    const book = this.book;
    if (!book) return;
    const pane = await this.followingPdf();
    const count = pane?.pageCount || Number.MAX_SAFE_INTEGER;
    const target = Math.min(Math.max(1, page), count);
    const point = { page: target, fraction };
    // 跳到页首时贴顶（0.02），否则停在两边共用的基准线上
    const pdfRatio = atBaseline ? this.ratioFor("pdf") : 0.02;
    const markdownRatio = atBaseline ? this.ratioFor("markdown") : 0.02;
    this.quiet.pdf.hold(this.settings.quietMs * 2);
    this.quiet.markdown.hold(this.settings.quietMs * 2);
    pane?.scrollTo(point, pdfRatio);
    const entry = stayInFile ? null : fileForPage(book.index, target, this.markdownView?.file?.path ?? null);
    const leaf = this.markdownLeaf;
    if (entry && leaf && this.markdownView?.file?.path !== entry.path) {
      const file = this.app.vault.getAbstractFileByPath(entry.path);
      if (file instanceof TFile) {
        await leaf.openFile(file, { active: false });
        await delay(60);
      }
    }
    const view = this.markdownView;
    if (view) {
      // 跳到页首：PDF 页顶贴顶，正文按阅读线上的那一行跟过去（阅读线上两边始终是同一行）；对不上时正文也按页首贴顶
      const place = (current: MarkdownView) => {
        if (fraction !== 0 || !this.followPdfByLines(current, target)) scrollMarkdownTo(current, point, markdownRatio);
      };
      place(view);
      window.requestAnimationFrame(() => {
        this.quiet.markdown.hold(this.settings.quietMs);
        const latest = this.markdownView;
        if (latest) place(latest);
      });
    }
    this.prefetchLines(target);
    this.setCurrent(target);
    this.setShade(this.settings.shadeStyle !== "off" ? target : null);
    this.refreshStatus(target);
  }

  /** 程序跳到某页后：当前页、印刷页、章名按这一页的段算（不等正文滚动事件） */
  private setCurrent(page: number): void {
    this.currentPage = page;
    const view = this.markdownView;
    if (!view) return;
    const text = modeOf(view) === "preview" ? view.data : view.editor.getValue();
    const parsed = parsedText(text);
    const found = segmentForPageOrGap(parsed.segments, page);
    this.currentPrinted = found && !found.gap ? found.segment.printed : null;
    this.currentHeading = this.headingAt(view, found ? (found.gap ? found.segment.to : found.segment.from) : 0);
  }

  /**
   * 工具条目录里点了第 index 条标题：它在别的文件就先打开那个文件，再把它放到两边的阅读线上
   * （PDF 按标题所在页、页内比例跟过去）。放在阅读线而不贴顶，是因为工具条上的当前标题按阅读线算，
   * 贴顶时短小节会马上显示成下一节。没有标题的文件（fileOnly 文件节点）只滚到文件开头。
   */
  async jumpToHeading(index: number): Promise<void> {
    const book = this.book;
    const outline = this.bookOutline();
    const target = outline?.headings[index];
    const leaf = this.markdownLeaf;
    if (!book || !outline || !target || !leaf) return;
    if (this.markdownView?.file?.path !== target.file) {
      const file = this.app.vault.getAbstractFileByPath(target.file);
      if (!(file instanceof TFile)) return;
      this.quiet.markdown.hold(this.settings.quietMs * 2);
      await leaf.openFile(file, { active: false });
      await delay(60);
    }
    const current = this.markdownView;
    if (!current) return;
    const targetFile = current.file?.path ?? "";
    if (target.fileOnly) {
      const cm = modeOf(current) !== "preview" ? editorViewOf(current) : null;
      if (cm) scrollOffsetToBaseline(cm, 0, this.ratioFor("markdown"));
      else scrollerOf(current)?.scrollTo({ top: 0 });
      this.currentHeading = headingInBook(outline, targetFile, 0);
      this.refreshStatus();
      return;
    }
    const parsed = parsedText(modeOf(current) === "preview" ? current.data : current.editor.getValue());
    const offset = Math.min(target.offset, parsed.text.length);
    const at = pageAtOffset(parsed.text, offset, parsed.anchors, parsed.segments);
    if (!at) return;
    const fraction = at.to > at.from ? Math.min(1, Math.max(0, (offset - at.from) / (at.to - at.from))) : 0;
    // 标题跳转由正文领跑：标题放在阅读线上，PDF 按逐行对齐跟过来（文字层读到后再对时也按正文对，不把正文拽走）
    this.leader.input("markdown");
    await this.jumpToPage(at.page, fraction, true, true);
    // 编辑视图按页内比例只是估计（行高不均），再按偏移精确对一次，然后让 PDF 跟正文对齐
    const latest = this.markdownView;
    const cm = latest && modeOf(latest) !== "preview" ? editorViewOf(latest) : null;
    const ratio = this.ratioFor("markdown");
    if (cm) scrollOffsetToBaseline(cm, offset, ratio);
    window.requestAnimationFrame(() => {
      this.quiet.markdown.hold(this.settings.quietMs);
      if (cm) scrollOffsetToBaseline(cm, offset, ratio);
      this.syncFromMarkdown(true);
    });
    this.currentHeading = headingInBook(outline, latest?.file?.path ?? target.file, offset);
    this.refreshStatus();
  }

  async step(delta: number): Promise<void> {
    await this.jumpToPage(this.currentPage + delta, 0);
    this.onPractice?.("pageEdit");
  }

  zoom(delta: number | null): void {
    const pane = this.pdf;
    if (!pane?.viewer) return;
    if (delta === null) pane.viewer.currentScaleValue = "page-width";
    else pane.setScale(pane.scale + delta);
    window.setTimeout(() => this.refreshStatus(), 50);
  }

  // ---------- 状态 ----------

  private refreshStatus(pdfPage?: number): void {
    if (!this.book || !this.markdownLeaf) return;
    const page = pdfPage ?? this.currentPage;
    const printed = printedLabel(this.book.index, page, page === this.currentPage ? this.currentPrinted : null);
    const status: ToolbarStatus = {
      page,
      pageCount: this.pdf?.pageCount ?? 0,
      printed,
      scale: this.pdf?.scale ?? 1,
      outline: this.outlineStatus(),
      autoOpen: this.settings.autoOpen,
      mode: this.mode,
      pdfOpen: !!this.pdf,
      suspects: this.host.suspectsLeft(),
      pdfName: this.book.pdf.name,
      pdfSide: this.settings.pdfSide
    };
    this.toolbar.update(status);
    this.host.statusBar.show();
    this.host.statusBar.setText(`PDF ${page}/${status.pageCount || "?"}${printed ? ` · p.${printed}` : ""}${this.paused ? " ⏸" : ""}`);
  }

  /** 工具条标题菜单要的东西：整本书的标题、各自所在页、当前位置、显示偏好、这本书的展开记忆 */
  private outlineStatus(): OutlineStatus {
    const book = this.book;
    const outline = this.bookOutline();
    const settings = this.settings;
    return {
      headings: outline?.headings ?? [],
      tree: outline?.tree ?? { parents: [], children: [], roots: [] },
      pages: outline?.pages ?? [],
      file: this.markdownView?.file?.path ?? "",
      current: this.currentHeading,
      zh: getLanguage().toLowerCase().startsWith("zh"),
      style: settings.outlineStyle,
      pageMode: settings.outlinePages,
      showLevel: settings.outlineShowLevel,
      showPage: settings.outlineShowPage,
      pinButton: settings.outlinePinButton,
      pinned: settings.outlinePinButton && settings.outlinePinned,
      book: (book && settings.outlineBooks[book.pdf.path]) || EMPTY_BOOK_STATE
    };
  }

  /** 工具条上显示的东西在别处变了（疑字清单判了一条等） */
  statusChanged(): void {
    this.refreshStatus();
  }

  settingsChanged(): void {
    this.toolbar.place();
    this.updateCurrentFromMarkdown();
    this.refreshBaselines();
  }

  // ---------- 逐字高亮 ----------

  private scheduleSelection(): void {
    if (!this.settings.wordHighlight) return;
    if (this.selectionTimer !== null) window.clearTimeout(this.selectionTimer);
    this.selectionTimer = window.setTimeout(() => {
      this.selectionTimer = null;
      void this.onMarkdownSelection();
    }, 120);
  }

  /** 正文选中 → PDF 高亮 */
  async onMarkdownSelection(): Promise<boolean> {
    if (Date.now() < this.suppressSelectionUntil) return false;
    // 正文自己开始选字了：PDF 选字时打在正文上的旧高亮收掉
    this.clearMarkdownHit();
    const view = this.markdownView;
    if (!view || !this.book) return false;
    let text: string;
    let from: number;
    let to: number;
    if (modeOf(view) === "preview") {
      const selection = activeWindow.getSelection();
      const query = selection?.toString() ?? "";
      if (!selection || !query.trim() || !selection.rangeCount) {
        this.highlighter.clear();
        return false;
      }
      text = view.data;
      const section = (selection.anchorNode?.instanceOf(HTMLElement) ? selection.anchorNode : selection.anchorNode?.parentElement)?.closest<HTMLElement>("[data-aps-line-start]");
      const parsed = parsedText(text);
      const line = Number(section?.dataset.apsLineStart ?? 0);
      const lineFrom = parsed.lineStarts[Math.min(line, parsed.lineStarts.length - 1)] ?? 0;
      from = text.indexOf(query, lineFrom);
      if (from === -1) from = lineFrom;
      to = from + query.length;
    } else {
      const editor = view.editor;
      text = editor.getValue();
      from = editor.posToOffset(editor.getCursor("from"));
      to = editor.posToOffset(editor.getCursor("to"));
    }
    if (to <= from) {
      this.highlighter.clear();
      return false;
    }
    const parsed = parsedText(text);
    const at = pageAtOffset(text, from, parsed.anchors, parsed.segments);
    if (!at) return false;
    const pane = await this.followingPdf();
    if (!pane) return false;
    const progress = at.to > at.from ? (from - at.from) / (at.to - at.from) : 0;
    const shown = await this.highlighter.show(pane, {
      page: at.page,
      query: text.slice(from, to),
      context: { before: text.slice(Math.max(0, from - 40), from), after: text.slice(to, to + 40), progress }
    }, true, this.ratioFor("pdf"));
    if (shown) this.onPractice?.("highlight");
    return shown;
  }

  /** PDF 上选字 → 正文里标出对应文字（三种视图都画；不改焦点、不动 PDF 那边的选区） */
  async onPdfSelection(): Promise<boolean> {
    if (!this.settings.wordHighlight) return false;
    const pane = this.pdf;
    const selection = activeWindow.getSelection();
    if (!pane || !selection || selection.isCollapsed || !selection.rangeCount) {
      this.clearMarkdownHit();
      return false;
    }
    const range = selection.getRangeAt(0);
    const node = range.startContainer.instanceOf(HTMLElement) ? range.startContainer : range.startContainer.parentElement;
    const layer = node?.closest<HTMLElement>(".textLayer");
    const pageElement = node?.closest<HTMLElement>(".page[data-page-number]");
    if (!layer || !pageElement || !pane.container?.contains(layer)) {
      this.clearMarkdownHit();
      return false;
    }
    const query = selection.toString();
    if (!query.trim()) {
      this.clearMarkdownHit();
      return false;
    }
    const page = Number(pageElement.dataset.pageNumber);
    const found = await this.selectInMarkdown(page, query, selectionContext(range, layer));
    if (!found) this.clearMarkdownHit();
    return found;
  }

  /** 收掉 PDF 选字时打在正文上的高亮（实时预览、源码模式是编辑器装饰，阅读视图是 CSS 自定义高亮） */
  private clearMarkdownHit(): void {
    clearReadingHighlight();
    const view = this.markdownView;
    if (!view || modeOf(view) === "preview") return;
    editorViewOf(view)?.dispatch({ effects: setMarkdownHit.of(null) });
  }

  /** 阅读视图里把 [from, to) 对应的字标出来：段落可能还没滚到/渲染出来，隔几帧再试；标上了也要确认真的落在可见区域 */
  private async highlightInPreview(view: MarkdownView, parsed: Parsed, from: number, to: number, queries: string[], context: SelectionContext, point: { page: number; fraction: number }, ratio: number): Promise<boolean> {
    for (let attempt = 0; attempt < 10; attempt += 1) {
      if (this.markdownView !== view) return false;
      if (highlightReadingRange(view, parsed, from, to, queries, context)) {
        if (readingHighlightVisible(view)) return true;
        // 对上了但目标段不在可视区（阅读视图按需渲染，滚动可能还没到位）：清掉重来，并再滚一次
        clearReadingHighlight();
        scrollMarkdownTo(view, point, ratio);
      }
      await delay(60);
    }
    clearReadingHighlight();
    return false;
  }

  /**
   * 在第 page 页的锚点段里找 query，选中并滚到基准线（必要时先打开所在文件）。
   * whole 给了就改由它在全文里定位（返回全文偏移），疑字链接用：这一页段里没有时还要找本页的脚注。
   */
  async selectInMarkdown(page: number, query: string, context: { before?: string; after?: string; progress?: number }, whole?: (text: string) => [number, number] | null): Promise<boolean> {
    const book = this.book;
    const leaf = this.markdownLeaf;
    if (!book || !leaf) return false;
    const entry = fileForPage(book.index, page, this.markdownView?.file?.path ?? null);
    if (entry && this.markdownView?.file?.path !== entry.path) {
      const file = this.app.vault.getAbstractFileByPath(entry.path);
      if (file instanceof TFile) {
        await leaf.openFile(file, { active: false });
        await delay(60);
      }
    }
    const view = this.markdownView;
    if (!view) return false;
    const text = modeOf(view) === "preview" ? view.data : view.editor.getValue();
    const parsed = parsedText(text);
    const segment = segmentForPage(parsed.segments, page);
    const base = segment?.from ?? 0;
    const local = whole ? null : locateInSegment(segment ? text.slice(segment.from, segment.to) : text, query, context);
    const found = whole ? whole(text) : local && ([base + local[0], base + local[1]] as [number, number]);
    if (!found) return false;
    const [from, to] = found;
    this.suppressSelectionUntil = Date.now() + 400;
    this.quiet.markdown.hold(this.settings.quietMs * 2);
    this.clearMarkdownHit();
    if (modeOf(view) === "preview") {
      // 落在注释区（不在本页段里）时比例会超出 0–1，夹住
      const fraction = segment && segment.to > segment.from ? Math.min(1, Math.max(0, (from - segment.from) / (segment.to - segment.from))) : 0;
      scrollMarkdownTo(view, { page, fraction }, this.ratioFor("markdown"));
      this.setCurrent(page);
      this.refreshStatus(page);
      // 阅读视图里没有可用的编辑器选区：用 CSS 自定义高亮按渲染出来的文字画（PDF 原文、源码这一段都试）
      await this.highlightInPreview(view, parsed, from, to, [query, text.slice(from, to)], context, { page, fraction }, this.ratioFor("markdown"));
      return true;
    }
    const editor = view.editor;
    editor.setSelection(editor.offsetToPos(from), editor.offsetToPos(to));
    const cm = editorViewOf(view);
    if (cm) {
      const height = cm.scrollDOM.clientHeight;
      // 编辑器自己的选区只有拿着焦点才画得出来（选字时焦点在 PDF 窗格），所以另加一层装饰标记
      cm.dispatch({
        effects: [setMarkdownHit.of({ from, to }), EditorView.scrollIntoView(from, { y: "start", yMargin: height * this.ratioFor("markdown") })]
      });
    }
    this.setCurrent(page);
    this.setShade(this.settings.shadeStyle !== "off" ? page : null);
    this.refreshStatus(page);
    return true;
  }

  // ---------- 疑字链接 ----------

  /** focus: false 时不抢焦点（判字面板里换条，按键要留在面板） */
  async openSuspectLink(link: SuspectLink, options: { focus?: boolean } = {}): Promise<boolean> {
    const found = findNote(this.app, link.file);
    if (!found) {
      new Notice(`找不到笔记：${link.file}`);
      return false;
    }
    let leaf = this.markdownLeaf;
    if (!leaf || !this.leafAlive(leaf)) leaf = this.app.workspace.getLeaf(false);
    // 不抢焦点且已经开着这篇时不重开（重开会把焦点抢过去）
    const alreadyOpen = leaf.view instanceof MarkdownView && leaf.view.file?.path === found.path;
    if (options.focus !== false || !alreadyOpen) await leaf.openFile(found, { active: options.focus !== false });
    const book = await this.pairer.book(found);
    if (!book) {
      new Notice("这篇笔记没有配对的 PDF");
      return false;
    }
    await this.attachMarkdown(leaf, book);
    const text = await this.app.vault.cachedRead(found);
    let page = link.page;
    if (page === null) {
      const at = locateSuspect(text, link.text, link.ctx);
      const parsed = parsedText(text);
      page = at ? pageAtOffset(text, at[0], parsed.anchors, parsed.segments)?.page ?? 1 : 1;
    }
    const target = page;
    const selected = await this.selectInMarkdown(target, link.text, {}, (whole) => {
      const hit = locateLink(whole, parsedText(whole), link);
      return hit ? [hit.from, hit.to] : null;
    });
    const pane = await this.followingPdf();
    if (pane && link.text) {
      const inner = link.ctx.indexOf(link.text);
      const context = inner === -1 ? { before: link.ctx, after: link.ctx } : { before: link.ctx.slice(0, inner), after: link.ctx.slice(inner + link.text.length) };
      this.quiet.pdf.hold(this.settings.quietMs * 2);
      pane.scrollTo({ page: target, fraction: 0 }, 0.02);
      await this.highlighter.show(pane, { page: target, query: link.text, context }, true, this.ratioFor("pdf"));
    }
    if (!selected) new Notice(`第 ${target} 页里没找到「${link.text}」`);
    return selected;
  }

  // ---------- 修订请求 ----------

  async copyRevisionRequest(): Promise<string | null> {
    const view = this.markdownView;
    const book = this.book;
    if (!view?.file || !book) {
      new Notice("当前笔记没有配对的 PDF");
      return null;
    }
    const text = modeOf(view) === "preview" ? view.data : view.editor.getValue();
    const parsed = parsedText(text);
    const segment = segmentForPage(parsed.segments, this.currentPage);
    if (!segment) {
      new Notice("这篇笔记里没有当前页的锚点");
      return null;
    }
    const adapter = this.app.vault.adapter;
    const full = (path: string) => (adapter instanceof FileSystemAdapter ? adapter.getFullPath(path) : path);
    const selection = modeOf(view) === "preview" ? "" : view.editor.getSelection();
    const request = buildRevisionRequest({
      notePath: full(view.file.path),
      pdfPath: full(book.pdf.path),
      page: this.currentPage,
      printed: printedLabel(book.index, this.currentPage, segment.printed),
      segment: text.slice(segment.from, segment.to),
      selection
    });
    await navigator.clipboard.writeText(request);
    new Notice(`已复制第 ${this.currentPage} 页的修订请求`);
    return request;
  }

  // ---------- 补页码锚点 ----------

  async openPagemarkPreview(): Promise<boolean> {
    const view = this.markdownView;
    const book = this.book;
    const file = view?.file;
    if (!view || !book || !file) {
      new Notice("当前笔记没有配对的 PDF");
      return false;
    }
    const pane = await this.ensurePdf();
    if (!pane || !(await pane.waitReady())) {
      new Notice("PDF 还没打开好");
      return false;
    }
    const count = pane.pageCount;
    const original = view.editor.getValue();
    openPagemarkDialog(view.containerEl.doc, {
      filePath: file.path,
      reducedMotion: this.settings.reducedMotion,
      pageCount: count,
      range: suggestedPageRange(book.index, file.path, count),
      plan: async (from, to) => {
        const pages: Array<[number, string]> = [];
        for (let page = from; page <= to; page += 1) pages.push([page, await pane.pageText(page)]);
        return planPagemarks(original, pages);
      },
      write: async (proposals) => {
        let changed = false;
        await this.app.vault.process(file, (current) => {
          if (current !== original) {
            changed = true;
            return current;
          }
          return applyPagemarks(current, proposals);
        });
        if (changed) new Notice("笔记在预览之后改过，没有写入；请重新预览");
        else new Notice(`已插入 ${proposals.length} 个页码锚点`);
        await this.onFileChanged(file);
      }
    });
    return true;
  }

  // ---------- 手动绑定 ----------

  chooseAndBind(target: TFile | null = null, onBound: (() => void) | null = null): void {
    const file = target ?? this.markdownView?.file ?? this.app.workspace.getActiveFile();
    if (!file || file.extension !== "md") {
      new Notice("先打开这本书的一篇笔记");
      return;
    }
    new PdfSuggestModal(this.app, (pdf) => this.confirmBind(pdf, this.pairer.bindCandidates(file), onBound)).open();
  }

  /** 列出要写的笔记、用户勾选确认后，把 pdf 写进它们的 frontmatter */
  private confirmBind(pdf: TFile, candidates: TFile[], onBound: (() => void) | null = null): void {
    openBindDialog(this.markdownView?.containerEl.doc ?? this.app.workspace.containerEl.doc, {
      pdfPath: pdf.path,
      files: candidates.map((candidate) => candidate.path),
      reducedMotion: this.settings.reducedMotion,
      onConfirm: (paths) => {
        const files = candidates.filter((candidate) => paths.includes(candidate.path));
        void this.pairer.bind(files, pdf).then(async () => {
          new Notice(`已把 ${files.length} 篇笔记配到 ${pdf.name}`);
          await delay(200);
          const leaf = this.markdownLeaf ?? this.app.workspace.getMostRecentLeaf();
          if (leaf) await this.onActiveLeaf(leaf);
          onBound?.();
        });
      }
    });
  }

  // ---------- 配对失效的提示 ----------

  /** 写的 PDF 找不到、别的办法也找不到：提示并给「重新配对」 */
  private offerMissing(file: TFile, broken: BrokenLink): void {
    this.offer(`missing|${broken.root}|${broken.link}`,
      `找不到这本书的 PDF：${describeBroken(broken)}，库里没有这个文件。可能在 Obsidian 外改了名或挪了地方。`,
      "重新配对",
      () => this.chooseAndBind(file));
  }

  /** 写的 PDF 找不到、但按文件夹或同名找到了一份：提示并给「写回笔记」 */
  private offerFallback(file: TFile, book: Book): void {
    const broken = book.broken;
    if (!broken) return;
    this.offer(`fallback|${broken.root}|${broken.link}|${book.pdf.path}`,
      `${describeBroken(broken)}，库里找不到；先按「${book.pdf.path}」打开了。核对没错的话，把新位置写回笔记，下次就不再靠猜。`,
      "写回笔记",
      () => this.confirmBind(book.pdf, this.pairer.bindCandidates(file)));
  }

  /** 库里看到删了一份 PDF（Obsidian 外改名、移动时只报删和建） */
  pdfDeleted(file: TFile): void {
    const move = this.moves.deletedPdf({ path: file.path, size: file.stat.size, at: Date.now() });
    if (move) void this.pdfMoved(move.from, move.to);
  }

  pdfCreated(file: TFile): void {
    const move = this.moves.createdPdf({ path: file.path, size: file.stat.size, at: Date.now() });
    if (move) void this.pdfMoved(move.from, move.to);
  }

  /** PDF 从 from 挪到了 to（改名、移动）：还有笔记指着旧名的，提示并给「重新配对」 */
  async pdfMoved(from: string, to: string): Promise<void> {
    // Obsidian 里改名时，设置开了「自动更新内部链接」会顺手改 frontmatter；等它改完再看还剩哪些
    await delay(800);
    const pdf = this.app.vault.getAbstractFileByPath(to);
    if (!(pdf instanceof TFile)) return;
    const notes = this.pairer.notesPointingTo(from);
    if (!notes.length) return;
    this.offer(`moved|${from}|${to}`,
      `「${from}」像是改名或挪到了「${to}」，还有 ${notes.length} 篇笔记指着旧名。`,
      "重新配对",
      () => this.confirmBind(pdf, notes));
  }

  /** 右上角提示，带一个按钮；同一件事一次会话只提示一次 */
  private offer(key: string, message: string, action: string, run: () => void): void {
    if (this.offered.has(key)) return;
    this.offered.add(key);
    const notice = new Notice(createFragment((fragment) => {
      fragment.createDiv({ text: message });
      const button = fragment.createEl("button", { text: action, cls: "mod-cta aps-notice-action" });
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        notice.hide();
        run();
      });
    }), 30000);
  }

  /** 正文基准线处的页与页内比例（状态显示、测试用） */
  markdownPoint(): PagePoint | null {
    const view = this.markdownView;
    return view ? markdownPointAt(view, this.ratioFor("markdown")) : null;
  }

  /** PDF 基准线处的页与页内比例 */
  pdfPoint(): PagePoint | null {
    return this.pdf?.pointAtBaseline(this.ratioFor("pdf")) ?? null;
  }

  /** 逐行对齐排查用：正文基准线附近的对齐点、各点在两边的高度，以及正文 → PDF 算出的目标高度 */
  alignmentProbe(): { baseline: number; target: number | null; points: Array<{ offset: number; page: number; fraction: number; markdown: number | null; pdf: number | null }> } | null {
    const view = this.markdownView;
    const pane = this.pdf;
    const ratio = this.ratioFor("markdown");
    const point = view ? markdownPointAt(view, ratio) : null;
    const geometry = view ? markdownGeometry(view) : null;
    if (!view || !pane || !point || !geometry) return null;
    const points = this.lines.pointsNearOffset(parsedOf(view), point.offset);
    const heights = pane.heights();
    const baseline = geometry.baseline(ratio);
    return {
      baseline,
      target: pdfTargetForMarkdown(points, baseline, (offset) => geometry.heightAt(offset), heights),
      points: points.map((item) => ({ ...item, markdown: geometry.heightAt(item.offset), pdf: heights(item.page, item.fraction) }))
    };
  }

  get scroller(): HTMLElement | null {
    const view = this.markdownView;
    return view ? scrollerOf(view) : null;
  }
}

function describeBroken(broken: BrokenLink): string {
  return broken.from === "frontmatter" ? `笔记 frontmatter 写的「${broken.link}」` : `book.json 写的「${broken.link}」`;
}
