/**
 * 配对用到的纯数据：book.json 的形状、原稿 PDF 的命名、在一组 PDF 里挑唯一的那份。
 * 插件的 pairing.ts（连着 Obsidian 的 TFile）用这里。
 */
export const ATTACHMENTS_DIR = "attachments";
export const BOOK_JSON = `${ATTACHMENTS_DIR}/book.json`;
/** 原始扫描件/底稿另存为 `<书名>-原稿.pdf`，与主用 `<书名>.pdf` 成对 */
export const ORIGINAL_SUFFIX = "-原稿";

/** 是不是书文件夹里的 attachments/book.json */
export function isBookJsonPath(path: string): boolean {
  const normalized = path.replace(/\\/g, "/");
  return normalized === BOOK_JSON || normalized.endsWith(`/${BOOK_JSON}`);
}

export type PairSource = "frontmatter" | "book.json" | "folder" | "same-name";

export interface BookJsonFile {
  path?: string;
  pdfPages?: [number, number];
  printedPages?: string;
}

export interface BookJson {
  version?: number;
  title?: string;
  pdf?: string;
  /** 有文字层副本时记原件 */
  originalPdf?: string;
  pageCount?: number;
  /** 索引笔记（不在 files 里，但也算这本书） */
  indexNote?: string;
  /** 按书内顺序排列的章节文件（对象或直接写路径字符串都认） */
  files?: Array<BookJsonFile | string>;
  printedPageOffset?: number;
}

function stem(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1).replace(/\.[^.]+$/, "");
}

/**
 * 一组 PDF 里挑「唯一」的那份：只有一份就是它；
 * 主用 `X.pdf` 与原始底稿 `X-原稿.pdf` 成对时取主用 `X.pdf`。
 */
export function uniquePdf<T>(pdfs: T[], pathOf: (pdf: T) => string): T | null {
  if (pdfs.length === 1) return pdfs[0];
  if (pdfs.length === 2) {
    const [a, b] = pdfs;
    const sa = stem(pathOf(a));
    const sb = stem(pathOf(b));
    if (sa === `${sb}${ORIGINAL_SUFFIX}`) return b;
    if (sb === `${sa}${ORIGINAL_SUFFIX}`) return a;
  }
  return null;
}

/** 笔记 frontmatter 的 pdf 链接（linkpath，`[[]]` 里那段）是不是指着 path 这份 PDF：带文件夹的比路径结尾，只写文件名的比文件名，`.pdf` 可省 */
export function linkPointsTo(linkpath: string, path: string): boolean {
  const link = linkpath.replace(/\\/g, "/").replace(/^\.?\//, "").toLowerCase();
  const target = path.toLowerCase();
  const withExt = /\.pdf$/.test(link) ? link : `${link}.pdf`;
  if (withExt.includes("/")) return target === withExt || target.endsWith(`/${withExt}`);
  return target.slice(target.lastIndexOf("/") + 1) === withExt;
}

export interface PdfSighting {
  path: string;
  size: number;
  /** 毫秒时间戳 */
  at: number;
}

export interface PdfMove {
  from: string;
  to: string;
}

/**
 * 在 Obsidian 外改名、移动 PDF，库里只看到「少了一份」「多了一份」，不是改名。
 * 两件事相隔不到 windowMs、文件大小一样，就当是同一份挪了地方。先后顺序不论（跨盘移动可能先建后删）。
 */
export class PdfMoveDetector {
  private readonly seen: Record<"deleted" | "created", PdfSighting[]> = { deleted: [], created: [] };

  constructor(private readonly windowMs = 10_000) {}

  deletedPdf(sighting: PdfSighting): PdfMove | null {
    const other = this.take("created", sighting) ?? this.keep("deleted", sighting);
    return other ? { from: sighting.path, to: other.path } : null;
  }

  createdPdf(sighting: PdfSighting): PdfMove | null {
    const other = this.take("deleted", sighting) ?? this.keep("created", sighting);
    return other ? { from: other.path, to: sighting.path } : null;
  }

  /** 从另一边取走一份对得上的；对不上返回 null */
  private take(kind: "deleted" | "created", sighting: PdfSighting): PdfSighting | null {
    const fresh = (item: PdfSighting) => Math.abs(sighting.at - item.at) <= this.windowMs;
    this.seen.deleted = this.seen.deleted.filter(fresh);
    this.seen.created = this.seen.created.filter(fresh);
    const pool = this.seen[kind];
    const at = pool.findIndex((other) => other.size === sighting.size && other.path !== sighting.path);
    return at === -1 ? null : pool.splice(at, 1)[0];
  }

  private keep(kind: "deleted" | "created", sighting: PdfSighting): null {
    this.seen[kind].push(sighting);
    return null;
  }
}