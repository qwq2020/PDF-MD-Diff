import { MarkdownView, Plugin, TFile, type WorkspaceLeaf } from "obsidian";
import { SyncController } from "./controller";
import { editorExtensions, refreshLabels } from "./editor-ext";
import { parseSuspectLink, PROTOCOL_ACTION } from "./core/link";
import { listPathFor } from "./core/suspects";
import { editorViewOf } from "./markdown-pane";
import { LookPanelHost } from "./look-host";
import { OnboardingHost } from "./onboarding-host";
import { mergeSettings, nightActive, PdfMdDiffSettingTab, type PdfMdDiffSettings } from "./settings";
import { SuspectDesk } from "./suspect-desk";
import { suspectExtensions } from "./suspect-ext";
import { SUSPECT_VIEW, SuspectView } from "./suspect-view";

export default class PdfMdDiffPlugin extends Plugin {
  declare settings: PdfMdDiffSettings;
  controller!: SyncController;
  onboarding!: OnboardingHost;
  look!: LookPanelHost;
  suspects!: SuspectDesk;
  private settingTab: PdfMdDiffSettingTab | null = null;

  async onload(): Promise<void> {
    this.settings = mergeSettings(await this.loadData());
    const statusBar = this.addStatusBarItem();
    statusBar.addClass("aps-status");
    statusBar.hide();
    this.controller = new SyncController({
      app: this.app,
      settings: this.settings,
      saveSettings: () => this.saveSettings(),
      openSettings: () => this.openSettings(),
      openLook: () => this.look.open(),
      openSuspects: () => void this.openSuspects(),
      // 只数当前这本书的清单：换书的一瞬间判字面板还拿着上一本的
      suspectsLeft: () => {
        const list = this.suspects?.list;
        const book = this.controller?.book;
        if (!list || !book || list.path !== listPathFor(book.root, book.pdf.basename)) return null;
        return this.suspects.items.filter((item) => item.state !== "done").length;
      },
      statusBar
    });
    this.onboarding = new OnboardingHost(this);
    this.look = new LookPanelHost(this);
    this.suspects = new SuspectDesk({ app: this.app, controller: this.controller, marksEnabled: () => this.settings.suspectMarks });
    this.suspects.onShowInPanel = () => void this.openSuspects();
    // 判了一条、换了书：工具条上「判字 N」跟着变
    this.suspects.subscribe(() => this.controller.statusChanged());
    this.controller.onBookAttached = () => {
      this.onboarding.onBookAttached();
      void this.suspects.follow();
    };
    this.controller.onPractice = (id) => this.onboarding.practiced(id);
    this.settingTab = new PdfMdDiffSettingTab(this.app, this);
    this.addSettingTab(this.settingTab);
    // 夜间模式：跟随主题时，Obsidian 换亮暗主题会触发 css-change
    this.applyLook();
    this.registerEvent(this.app.workspace.on("css-change", () => this.applyLook()));

    this.registerEditorExtension(editorExtensions({
      labels: () => this.settings.pageLabels,
      shade: () => this.settings.shadeStyle,
      onLabelClick: (page) => void this.controller.jumpToPage(page)
    }));

    // 判字：右侧栏的面板（A），正文里的标记与悬停卡片（B）
    this.registerView(SUSPECT_VIEW, (leaf) => new SuspectView(leaf, this.suspects, () => this.settings.reducedMotion));
    this.registerEditorExtension(suspectExtensions({
      enabled: () => this.settings.suspectMarks,
      card: (key, close) => this.suspects.card(key, close)
    }));
    this.registerEvent(this.app.workspace.on("file-open", () => this.suspects.refreshMarks()));

    // 阅读视图：给每个段落记下源码行号，跟随时据此换算位置
    this.registerMarkdownPostProcessor((element, context) => {
      const info = context.getSectionInfo(element);
      if (!info) return;
      element.dataset.apsLineStart = String(info.lineStart);
      element.dataset.apsLineEnd = String(info.lineEnd);
    });

    this.registerEvent(this.app.workspace.on("active-leaf-change", (leaf) => void this.controller.onActiveLeaf(leaf)));
    this.registerEvent(this.app.workspace.on("layout-change", () => this.controller.onLayoutChange()));
    this.registerEvent(this.app.vault.on("modify", (file) => {
      if (!(file instanceof TFile)) return;
      void this.controller.onFileChanged(file);
      this.suspects.onFileChanged(file);
    }));
    this.registerEvent(this.app.metadataCache.on("changed", (file) => void this.controller.onFileChanged(file)));
    this.registerEvent(this.app.vault.on("rename", (file, oldPath) => {
      if (!(file instanceof TFile)) return;
      void this.controller.onFileChanged(file);
      if (isPdf(file)) void this.controller.pdfMoved(oldPath, file.path);
    }));
    // Obsidian 外改名、移动 PDF：库里只看到删一份、建一份，交给 controller 配成一次挪动。
    // 启动时库会把每个文件报一遍「建」，等布局好了再听
    this.registerEvent(this.app.vault.on("delete", (file) => {
      if (file instanceof TFile && isPdf(file)) this.controller.pdfDeleted(file);
    }));
    this.registerEvent(this.app.vault.on("create", (file) => {
      if (this.app.workspace.layoutReady && file instanceof TFile && isPdf(file)) this.controller.pdfCreated(file);
    }));

    this.registerObsidianProtocolHandler(PROTOCOL_ACTION, (params) => {
      const link = parseSuspectLink(params);
      if (link) void this.controller.openSuspectLink(link);
    });

    this.addRibbonIcon("book-open", "在旁边打开配对的 PDF", () => void this.openPdf());

    this.addCommand({
      id: "open-pdf",
      name: "在旁边打开配对的 PDF",
      checkCallback: (checking) => this.withMarkdown(checking, () => void this.openPdf())
    });
    this.addCommand({
      id: "previous-page",
      name: "上一页（正文与 PDF 一起翻）",
      checkCallback: (checking) => this.withBook(checking, () => void this.controller.step(-1))
    });
    this.addCommand({
      id: "next-page",
      name: "下一页（正文与 PDF 一起翻）",
      checkCallback: (checking) => this.withBook(checking, () => void this.controller.step(1))
    });
    this.addCommand({
      id: "toggle-pause",
      name: "暂停或恢复跟随",
      checkCallback: (checking) => this.withBook(checking, () => {
        this.controller.setMode(this.controller.paused ? (this.settings.bidirectional ? "both" : "one") : "paused");
      })
    });
    this.addCommand({
      id: "copy-revision-request",
      name: "复制本页修订请求",
      checkCallback: (checking) => this.withBook(checking, () => void this.controller.copyRevisionRequest())
    });
    this.addCommand({
      id: "insert-page-anchors",
      name: "补页码锚点（预览后写入）",
      checkCallback: (checking) => this.withBook(checking, () => void this.controller.openPagemarkPreview())
    });
    this.addCommand({
      id: "open-suspects",
      name: "打开判字面板（逐条判定疑字清单）",
      callback: () => void this.openSuspects()
    });
    this.addCommand({
      id: "open-look",
      name: "外观与布局",
      callback: () => this.look.open()
    });
    this.addCommand({
      id: "open-onboarding",
      name: "重新打开引导",
      callback: () => this.onboarding.show()
    });
    this.addCommand({
      id: "bind-pdf",
      name: "给这本书配对 PDF（写进全书笔记）",
      checkCallback: (checking) => this.withMarkdown(checking, () => this.controller.chooseAndBind())
    });

    this.app.workspace.onLayoutReady(() => {
      // 从主编辑区的正文窗格找书：最近活动的若是侧栏（判字面板）或 PDF，按它找不到书，工具条、判字面板就一直空着
      const workspace = this.app.workspace;
      const recent = workspace.getMostRecentLeaf(workspace.rootSplit);
      const note = recent?.view instanceof MarkdownView ? recent : workspace.getLeavesOfType("markdown").find((leaf) => leaf.getRoot() === workspace.rootSplit) ?? null;
      void this.controller.onActiveLeaf(note ?? recent ?? workspace.getMostRecentLeaf());
      // 首次启用：库里没有配了 PDF 的笔记就现在弹引导；有的话等第一次打开那样的笔记时弹
      this.onboarding.maybeShowOnLoad();
    });
  }

  onunload(): void {
    document.body.removeClass("aps-night", "aps-night-warm");
    this.onboarding?.dispose();
    this.look?.dispose();
    this.controller?.dispose();
    this.suspects?.dispose();
  }

  /** 判字面板：已开就翻到前面，没开就开在右侧栏 */
  async openSuspects(): Promise<void> {
    const workspace = this.app.workspace;
    let leaf: WorkspaceLeaf | null = workspace.getLeavesOfType(SUSPECT_VIEW)[0] ?? null;
    if (!leaf) {
      leaf = workspace.getRightLeaf(false);
      if (!leaf) return;
      await leaf.setViewState({ type: SUSPECT_VIEW, active: true });
    }
    await workspace.revealLeaf(leaf);
    await this.suspects.follow();
  }

  private withMarkdown(checking: boolean, run: () => void): boolean {
    const view = this.app.workspace.getActiveViewOfType(MarkdownView);
    if (!view?.file) return false;
    if (!checking) run();
    return true;
  }

  private withBook(checking: boolean, run: () => void): boolean {
    if (!this.controller.book || !this.controller.markdownView) return false;
    if (!checking) run();
    return true;
  }

  private async openPdf(): Promise<void> {
    const view = this.app.workspace.getActiveViewOfType(MarkdownView);
    if (view) await this.controller.onActiveLeaf(view.leaf);
    await this.controller.ensurePdf();
  }

  /** 打开 Obsidian 设置并切到本插件那一页（setting 不在公开类型里） */
  openSettings(): void {
    const setting = (this.app as unknown as { setting?: { open(): void; openTabById(id: string): void } }).setting;
    if (!setting) return;
    setting.open();
    setting.openTabById(this.manifest.id);
  }

  async saveSettings(): Promise<void> {
    await this.saveData(this.settings);
    // 设置在别处改了（工具条、设置页、引导）：外观面板开着就跟着变
    this.look?.refresh();
  }

  /**
   * 外观挂到 body 的类名上，样式见 styles/plugin.css：
   * aps-night（夜间模式生效，PDF 页面反色）、aps-night-warm（暖调）。当前页标示由编辑器图层按设置画，不挂类名（见 editor-ext.ts）
   */
  applyLook(): void {
    const body = document.body;
    const night = nightActive(this.settings.nightMode, body.hasClass("theme-dark"));
    body.toggleClass("aps-night", night);
    body.toggleClass("aps-night-warm", night && this.settings.nightTone === "warm");
  }

  settingsChanged(): void {
    this.applyLook();
    this.controller.settingsChanged();
    this.suspects.refreshMarks();
    this.settingTab?.refresh();
    // 标签开关、当前页标示样式：让各编辑器重画
    this.app.workspace.iterateAllLeaves((leaf) => {
      if (leaf.view instanceof MarkdownView) editorViewOf(leaf.view)?.dispatch({ effects: refreshLabels.of(null) });
    });
  }
}

function isPdf(file: TFile): boolean {
  return file.extension.toLowerCase() === "pdf";
}
