import { describe, expect, it } from "vitest";
import { isBookJsonPath, linkPointsTo, PdfMoveDetector, uniquePdf } from "../src/core/pairing";

describe("linkPointsTo", () => {
  it("只写文件名：比文件名，.pdf 可省，大小写不论", () => {
    expect(linkPointsTo("新史學.pdf", "书/新史學.pdf")).toBe(true);
    expect(linkPointsTo("新史學", "书/新史學.pdf")).toBe(true);
    expect(linkPointsTo("新史學.PDF", "新史學.pdf")).toBe(true);
    expect(linkPointsTo("新史學.pdf", "书/新史學-原稿.pdf")).toBe(false);
  });

  it("带文件夹：比路径结尾，不跨半截文件夹名", () => {
    expect(linkPointsTo("书/新史學.pdf", "库/书/新史學.pdf")).toBe(true);
    expect(linkPointsTo("书/新史學.pdf", "库/旧书/新史學.pdf")).toBe(false);
    expect(linkPointsTo("./书/新史學.pdf", "书/新史學.pdf")).toBe(true);
  });
});

describe("uniquePdf：一份书文件夹里的两份 PDF 算不算一对", () => {
  const pick = (names: string[]) => uniquePdf(names, (name) => name);
  it("主用 书名.pdf 与原始底稿 书名-原稿.pdf 成对，取主用那份", () => {
    expect(pick(["书/书名.pdf", "书/书名-原稿.pdf"])).toBe("书/书名.pdf");
    expect(pick(["书/书名-原稿.pdf", "书/书名.pdf"])).toBe("书/书名.pdf");
  });
  it("不按旧后缀 .文字层 配对", () => {
    expect(pick(["书/X.pdf", "书/X.文字层.pdf"])).toBeNull();
  });
  it("不相干的两份、三份都算不唯一", () => {
    expect(pick(["书/甲.pdf", "书/乙.pdf"])).toBeNull();
    expect(pick(["书/书名.pdf", "书/书名-原稿.pdf", "书/别的.pdf"])).toBeNull();
    expect(pick(["书/只有一份.pdf"])).toBe("书/只有一份.pdf");
  });
});

describe("isBookJsonPath：只认 attachments/book.json", () => {
  it("认 attachments/book.json，别处的不认", () => {
    expect(isBookJsonPath("书/attachments/book.json")).toBe(true);
    expect(isBookJsonPath("书/_数据/book.json")).toBe(false);
    expect(isBookJsonPath("attachments/book.json")).toBe(true);
    expect(isBookJsonPath("书/book.json")).toBe(false);
    expect(isBookJsonPath("书/attachments/别的.json")).toBe(false);
  });
});

describe("PdfMoveDetector", () => {
  it("先删后建、大小一样、相隔不久：算挪了地方", () => {
    const detector = new PdfMoveDetector(10_000);
    expect(detector.deletedPdf({ path: "a/旧.pdf", size: 100, at: 0 })).toBeNull();
    expect(detector.createdPdf({ path: "b/新.pdf", size: 100, at: 50 })).toEqual({ from: "a/旧.pdf", to: "b/新.pdf" });
  });

  it("先建后删也认", () => {
    const detector = new PdfMoveDetector(10_000);
    expect(detector.createdPdf({ path: "新.pdf", size: 7, at: 0 })).toBeNull();
    expect(detector.deletedPdf({ path: "旧.pdf", size: 7, at: 3000 })).toEqual({ from: "旧.pdf", to: "新.pdf" });
  });

  it("大小不一样、隔太久都不认；配过一次就不再配", () => {
    const detector = new PdfMoveDetector(10_000);
    detector.deletedPdf({ path: "旧.pdf", size: 100, at: 0 });
    expect(detector.createdPdf({ path: "别的.pdf", size: 101, at: 10 })).toBeNull();
    expect(detector.createdPdf({ path: "晚了.pdf", size: 100, at: 20_000 })).toBeNull();

    const again = new PdfMoveDetector(10_000);
    again.deletedPdf({ path: "旧.pdf", size: 5, at: 0 });
    expect(again.createdPdf({ path: "新.pdf", size: 5, at: 1 })).not.toBeNull();
    expect(again.createdPdf({ path: "再一份.pdf", size: 5, at: 2 })).toBeNull();
  });
});
