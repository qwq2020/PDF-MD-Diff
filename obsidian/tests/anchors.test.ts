import { describe, expect, it } from "vitest";
import {
  anchorProblems,
  footnoteRanges,
  footnotesForPage,
  frontmatterLength,
  pageAtOffset,
  pageSegments,
  parseAnchors,
  segmentForPage,
  stripAnchors
} from "../src/core/anchors";

const DOC = [
  "---",
  "pdf: \"[[书.pdf]]\"",
  "note: <!--pdf-page.99-->",
  "---",
  "",
  "引子一行",
  "",
  "<!--pdf-page.3--><!--p.112-->",
  "",
  "# 第一章",
  "",
  "第一段正文，跨页<!--pdf-page.4--><!--p.113-->接着写。[^1]",
  "",
  "第二段。",
  "",
  "[^1]: <!--pdf-page.4--><!--p.113--> 注文一",
  "[^2]: <!--pdf-page.3--><!--p.112--> 注文二",
  "    续行",
  ""
].join("\n");

describe("anchors", () => {
  it("skips frontmatter", () => {
    expect(DOC.slice(0, frontmatterLength(DOC))).toMatch(/---\n$/);
    expect(parseAnchors(DOC).some((anchor) => anchor.page === 99)).toBe(false);
  });

  it("parses page and printed anchors, flags footnotes", () => {
    const anchors = parseAnchors(DOC);
    expect(anchors.map((a) => [a.page, a.printed, a.footnote])).toEqual([
      [3, "112", false],
      [4, "113", false],
      [4, "113", true],
      [3, "112", true]
    ]);
  });

  it("finds footnote ranges with continuation lines", () => {
    const ranges = footnoteRanges(DOC);
    expect(ranges).toHaveLength(2);
    expect(DOC.slice(...ranges[1])).toContain("续行");
  });

  it("cuts pages, mid-line seams, stops body at footnotes", () => {
    const segments = pageSegments(DOC);
    expect(segments.map((s) => [s.page, !!s.lead])).toEqual([[2, true], [3, false], [4, false]]);
    const page4 = segmentForPage(segments, 4)!;
    expect(DOC.slice(page4.from, page4.to)).toMatch(/^<!--pdf-page\.4-->/);
    expect(DOC.slice(page4.from, page4.to)).not.toContain("注文一");
    const page3 = segmentForPage(segments, 3)!;
    expect(DOC.slice(page3.from, page3.to)).toContain("第一段正文，跨页");
  });

  it("looks up the page at an offset, including footnotes", () => {
    expect(pageAtOffset(DOC, DOC.indexOf("接着写"))?.page).toBe(4);
    expect(pageAtOffset(DOC, DOC.indexOf("第一章"))?.page).toBe(3);
    expect(pageAtOffset(DOC, DOC.indexOf("注文二"))).toMatchObject({ page: 3, footnote: true });
    expect(pageAtOffset(DOC, DOC.indexOf("续行"))).toMatchObject({ page: 3, footnote: true });
    expect(pageAtOffset("无锚点", 1)).toBeNull();
  });

  it("lists footnotes of a page", () => {
    const notes = footnotesForPage(DOC, 4);
    expect(notes).toHaveLength(1);
    expect(DOC.slice(...notes[0])).toContain("注文一");
  });

  it("reports duplicate and out-of-order anchors", () => {
    const text = "<!--pdf-page.2-->a<!--pdf-page.1-->b<!--pdf-page.2-->c";
    expect(anchorProblems(parseAnchors(text))).toHaveLength(2);
    expect(anchorProblems(parseAnchors(DOC))).toEqual([]);
  });

  it("strips anchors", () => {
    expect(stripAnchors("a<!--pdf-page.3--><!--p.12-->b")).toBe("ab");
  });
});

import { headingIndexBefore, headingPath, headings, outline, siblingsOf } from "../src/core/headings";

describe("headings", () => {
  it("finds the nearest heading before an offset, skipping code fences", () => {
    const text = "---\na: 1\n---\n# 第一章\n正文\n```\n# 不是标题\n```\n## 第一节 <!--pdf-page.3-->\n更多";
    const list = headings(text);
    expect(list[headingIndexBefore(list, text.indexOf("正文"))]?.text).toBe("第一章");
    expect(list[headingIndexBefore(list, text.indexOf("更多"))]).toMatchObject({ level: 2, text: "第一节" });
    expect(headingIndexBefore(list, 2)).toBe(-1);
  });

  it("显示用的标题去掉脚注引用、链接与粗体记号", () => {
    const text = "##### (3) 统一度量衡[^90]\n## 第八节 秦汉的学术 ^{[^401]}\n### **一**、[[某页|董卓]]之乱";
    expect(headings(text).map((item) => item.text)).toEqual(["(3) 统一度量衡", "第八节 秦汉的学术", "一、董卓之乱"]);
  });

  it("上下级：上级是前面最近的、# 更少的标题；跳级照挂", () => {
    const text = ["# 甲", "## 甲一", "#### 甲一（跳级）", "### 甲一子", "## 甲二", "# 乙", "### 乙下"].join("\n");
    const list = headings(text);
    const tree = outline(list);
    expect(tree.roots).toEqual([0, 5]);
    expect(tree.children[1]).toEqual([2, 3]);
    expect(headingPath(tree, 3).map((index) => list[index].text)).toEqual(["甲", "甲一", "甲一子"]);
    expect(headingPath(tree, 6).map((index) => list[index].text)).toEqual(["乙", "乙下"]);
    expect(headingPath(tree, -1)).toEqual([]);
    expect(siblingsOf(tree, 4)).toEqual([1, 4]);
    expect(siblingsOf(tree, 5)).toEqual([0, 5]);
  });
});

import { segmentForPageOrGap } from "../src/core/anchors";

describe("约定第 2 版的几条", () => {
  it("章首：物理页锚点在章标题前，印刷页锚点分开写在标题后，也算本页的印刷页", () => {
    const text = "<!--pdf-page.9-->\n\n# 第一章\n\n<!--p.1-->\n\n正文<!--pdf-page.10--><!--p.2-->接着";
    expect(parseAnchors(text).map((a) => [a.page, a.printed])).toEqual([[9, "1"], [10, "2"]]);
  });

  it("印刷页锚点不会借用到下一页去", () => {
    const text = "<!--pdf-page.1-->\n\n封面\n\n<!--pdf-page.2--><!--p.ii-->";
    expect(parseAnchors(text).map((a) => a.printed)).toEqual([null, "ii"]);
  });

  it("缺页：两个锚点之间缺的页算前一页", () => {
    const text = "<!--pdf-page.3-->甲<!--pdf-page.6-->乙";
    const segments = pageSegments(text);
    expect(segmentForPageOrGap(segments, 6)).toMatchObject({ gap: false, segment: { page: 6 } });
    expect(segmentForPageOrGap(segments, 4)).toMatchObject({ gap: true, segment: { page: 3 } });
    expect(segmentForPageOrGap(segments, 2)).toBeNull();
    // 比本文件最大页还大：不在本文件里，交给调用方换文件
    expect(segmentForPageOrGap(segments, 7)).toBeNull();
  });

  it("局部倒序只列为问题，不影响按页取段", () => {
    const text = "<!--pdf-page.5-->甲<!--pdf-page.7-->乙<!--pdf-page.6-->丙<!--pdf-page.8-->丁";
    expect(anchorProblems(parseAnchors(text))).toHaveLength(1);
    const segment = segmentForPage(pageSegments(text), 6)!;
    expect(text.slice(segment.from, segment.to)).toContain("丙");
  });
});

describe("脚注跨页", () => {
  it("只有印刷页锚点、没有物理页锚点的文件不再换算", () => {
    const text = "<!--p.107-->\n\n# 题\n\n正文<!--p.108-->接着\n\n[^1]: <!--p.107--> 注";
    expect(parseAnchors(text)).toEqual([]);
  });

  it("脚注跨页：注文中间的锚点之后算下一页", () => {
    const text = "<!--pdf-page.4-->正文[^1]\n\n[^1]: <!--pdf-page.4--><!--p.10--> 前半<!--pdf-page.5--><!--p.11-->后半\n";
    expect(pageAtOffset(text, text.indexOf("前半"))?.page).toBe(4);
    expect(pageAtOffset(text, text.indexOf("后半"))?.page).toBe(5);
  });
});
