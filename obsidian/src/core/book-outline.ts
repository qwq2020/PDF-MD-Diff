/**
 * 整本书的目录：按书内文件顺序，把每个章节文件的标题合成一棵书目录。
 *
 * 每个文件在自己的范围内独立建树（层级只看本文件的 `#` 个数），文件之间不互相挂载：
 * 上一章结尾没收束的 `#` 不会把下一章开头的 `##` 挂到自己名下。
 * 某个文件一个标题都没有时（如只有链接列表的 00-可跳转目录.md），补一行文件节点，文字是文件名（不带 .md）。
 * 纯数据，不碰 Obsidian。
 */
import { pageSegments, parseAnchors } from "./anchors";
import { headings as parseHeadings, outline as buildTree, type Heading, type Outline } from "./headings";
import { headingPages, type HeadingPage } from "./outline-view";

export interface OutlineFileInput {
  /** 库内路径，作为标题编号的一部分，决定跨文件唯一性 */
  path: string;
  /** 文件名（带 .md），淡色文件名边界提示用 */
  name: string;
  text: string;
}

export interface BookHeading extends Heading {
  /** 所属文件的库内路径 */
  file: string;
  /** 所属文件名（带 .md） */
  fileName: string;
  /** 文件里没有任何标题时补的一行（offset 恒为 0） */
  fileOnly?: boolean;
}

/** 某个文件解析好的标题与页码（用于按文件缓存，文本没变就不重算） */
export interface OutlineFileContent {
  path: string;
  name: string;
  /** 文件里的标题；空数组表示没有标题，合成时补文件节点 */
  headings: Heading[];
  /** 与 headings 一一对应的页码；headings 为空时是文件节点的页码（可能只有 1 项） */
  pages: HeadingPage[];
}

/** 每个文件在 headings 里的区间 [start, start + count) */
export interface BookOutlineSlot {
  path: string;
  name: string;
  start: number;
  count: number;
}

export interface BookOutline {
  headings: BookHeading[];
  pages: HeadingPage[];
  tree: Outline;
  slots: BookOutlineSlot[];
}

function displayName(name: string): string {
  return name.replace(/\.md$/i, "");
}

/** 解析一个文件的标题与页码。printed 把物理页换成印刷页（书有 printedPageOffset 时用）。 */
export function outlineFileContent(input: OutlineFileInput, printed: (page: number, fromAnchor: string | null) => string | null): OutlineFileContent {
  const local = parseHeadings(input.text);
  const segments = pageSegments(input.text, parseAnchors(input.text));
  if (!local.length) {
    const page = headingPages([{ level: 1, text: "", offset: 0 }], segments, printed)[0];
    return { path: input.path, name: input.name, headings: [], pages: [page] };
  }
  return { path: input.path, name: input.name, headings: local, pages: headingPages(local, segments, printed) };
}

/** 把各文件解析好的标题合成为全书目录：文件内独立建树，文件间不互相挂载。 */
export function combineBookOutline(files: OutlineFileContent[]): BookOutline {
  const headings: BookHeading[] = [];
  const pages: HeadingPage[] = [];
  const parents: number[] = [];
  const children: number[][] = [];
  const roots: number[] = [];
  const slots: BookOutlineSlot[] = [];

  for (const file of files) {
    const start = headings.length;
    if (!file.headings.length) {
      // 没有标题的文件：补一行文件节点，页码按文件开头算（与标题在第一个锚点前时一致）
      headings.push({ level: 1, text: displayName(file.name), offset: 0, file: file.path, fileName: file.name, fileOnly: true });
      pages.push(file.pages[0] ?? { page: 0, printed: null });
      parents.push(-1);
      children.push([]);
      roots.push(start);
    } else {
      const tree = buildTree(file.headings);
      file.headings.forEach((heading, index) => {
        headings.push({ ...heading, file: file.path, fileName: file.name });
        pages.push(file.pages[index] ?? { page: 0, printed: null });
        const parent = tree.parents[index];
        parents.push(parent >= 0 ? start + parent : -1);
        children.push(tree.children[index].map((child) => start + child));
        if (parent < 0) roots.push(start + index);
      });
    }
    slots.push({ path: file.path, name: file.name, start, count: headings.length - start });
  }

  return { headings, pages, tree: { parents, children, roots }, slots };
}

/** 一步到位的便捷入口：文本进，整本书目录出（单测、预览用）。 */
export function buildBookOutline(files: OutlineFileInput[], printed: (page: number, fromAnchor: string | null) => string | null): BookOutline {
  return combineBookOutline(files.map((file) => outlineFileContent(file, printed)));
}

/**
 * 当前文件里偏移 offset 处的标题（之前最近的）在全书 headings 里的序号。
 * offset 在该文件第一个标题之前返回 -1（与单文件时 headingIndexBefore 一致）。
 */
export function headingInBook(outline: BookOutline, file: string, offset: number): number {
  const slot = outline.slots.find((candidate) => candidate.path === file);
  if (!slot) return -1;
  let low = slot.start;
  let high = slot.start + slot.count - 1;
  let found = -1;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (outline.headings[mid].offset <= offset) {
      found = mid;
      low = mid + 1;
    } else high = mid - 1;
  }
  return found;
}