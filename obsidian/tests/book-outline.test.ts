import { describe, expect, it } from "vitest";
import { buildBookOutline, headingInBook, type OutlineFileInput } from "../src/core/book-outline";
import { headingIds } from "../src/core/outline-view";

const FILES: OutlineFileInput[] = [
  {
    path: "书/01-第一章.md",
    name: "01-第一章.md",
    text: ["---", "pdf: \"[[书.pdf]]\"", "---", "<!--pdf-page.5--><!--p.1-->", "# 第一章", "<!--pdf-page.6--><!--p.2-->", "## 第一节", "正文"].join("\n")
  },
  {
    path: "书/02-第二章.md",
    name: "02-第二章.md",
    text: ["<!--pdf-page.7--><!--p.3-->", "## 续记", "<!--pdf-page.8--><!--p.4-->", "# 第二章", "## 注释"].join("\n")
  },
  {
    path: "书/00-可跳转目录.md",
    name: "00-可跳转目录.md",
    text: ["---", "pdf: \"[[书.pdf]]\"", "---", "<!--pdf-page.1-->"].join("\n")
  }
];

const printed = (page: number) => (page - 4 >= 1 ? String(page - 4) : null);

describe("整本书目录", () => {
  const outline = buildBookOutline(FILES, (page, anchor) => anchor ?? printed(page));

  it("按文件顺序拼标题；文件间不互相挂载（第二文件从 H2 起头也是书的顶层）", () => {
    expect(outline.headings.map((heading) => heading.text)).toEqual(["第一章", "第一节", "续记", "第二章", "注释", "00-可跳转目录"]);
    expect(outline.tree.roots).toEqual([0, 2, 3, 5]);
    expect(outline.tree.parents[0]).toBe(-1);
    expect(outline.tree.parents[1]).toBe(0);
    expect(outline.tree.parents[2]).toBe(-1);
    expect(outline.tree.children[3]).toEqual([4]);
    expect(outline.tree.children[0]).toEqual([1]);
  });

  it("每个文件的标题带所属文件；没有标题的文件补一行文件名节点", () => {
    expect(outline.headings[0]).toMatchObject({ file: "书/01-第一章.md", fileName: "01-第一章.md" });
    expect(outline.headings[5]).toMatchObject({ file: "书/00-可跳转目录.md", text: "00-可跳转目录", fileOnly: true, offset: 0 });
    expect(outline.slots.map((slot) => [slot.path, slot.start, slot.count])).toEqual([
      ["书/01-第一章.md", 0, 2],
      ["书/02-第二章.md", 2, 3],
      ["书/00-可跳转目录.md", 5, 1]
    ]);
  });

  it("页码按各文件自己的锚点段算，印刷页经回调补全", () => {
    expect(outline.pages).toEqual([
      { page: 5, printed: "1" },
      { page: 6, printed: "2" },
      { page: 7, printed: "3" },
      { page: 8, printed: "4" },
      { page: 8, printed: "4" },
      { page: 1, printed: null }
    ]);
  });

  it("跨文件同名标题编号不冲突", () => {
    const files: OutlineFileInput[] = [
      { path: "书/01.md", name: "01.md", text: "# 第一章\n## 注释" },
      { path: "书/02.md", name: "02.md", text: "# 第二章\n## 注释" }
    ];
    const book = buildBookOutline(files, () => null);
    const ids = headingIds(book.headings, book.tree, "书/01.md");
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("按当前文件和偏移找全书标题序号；文件第一个标题之前返回 -1", () => {
    const second = FILES[1].text;
    expect(headingInBook(outline, "书/01-第一章.md", 0)).toBe(-1);
    expect(headingInBook(outline, "书/01-第一章.md", FILES[0].text.indexOf("# 第一章"))).toBe(0);
    expect(headingInBook(outline, "书/02-第二章.md", second.indexOf("## 续记"))).toBe(2);
    expect(headingInBook(outline, "书/02-第二章.md", second.indexOf("# 第二章"))).toBe(3);
    expect(headingInBook(outline, "书/02-第二章.md", 0)).toBe(-1);
    expect(headingInBook(outline, "书/00-可跳转目录.md", 0)).toBe(5);
    expect(headingInBook(outline, "书/不存在.md", 10)).toBe(-1);
  });
});