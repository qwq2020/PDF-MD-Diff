import { browser, expect } from "@wdio/globals";
import { before, describe, it } from "mocha";
import { FILE, openBookFile, SCREENSHOTS, settle, windowSize } from "./helpers";

/* eslint-disable @typescript-eslint/no-explicit-any */

async function crumbsText(): Promise<string> {
  return browser.execute(() => (document.querySelector(".aps-toolbar .aps-crumbs")?.getAttribute("title") ?? "").replace(/\s*›\s*/g, "›"));
}

describe("整本书目录（多文件书）", function () {
  before(async function () {
    await windowSize(1600, 1000);
    await browser.executeObsidian(async ({ app }) => {
      const plugin = (app as any).plugins.plugins["pdf-md-diff"];
      plugin.settings.onboarded = true;
      plugin.settings.outlineStyle = "tree";
      await plugin.saveSettings();
    });
    await openBookFile(FILE("02-史學之界說"));
  });

  it("目录列出整本书：00-可跳转目录排最前（补文件节点），换文件处有淡色文件名", async () => {
    await browser.$(".aps-toolbar .aps-crumb").click();
    await browser.$(".aps-outline-pop .aps-ol-search").waitForDisplayed();
    const info = await browser.execute(() => ({
      rows: [...document.querySelectorAll(".aps-outline-pop .aps-ol-item .aps-ol-text")].map((el) => el.textContent),
      files: [...document.querySelectorAll(".aps-outline-pop .aps-ol-file")].map((el) => el.textContent),
      here: document.querySelector<HTMLElement>(".aps-ol-item[data-here]")?.querySelector(".aps-ol-text")?.textContent ?? "",
      fileOnlyLevel: document.querySelector<HTMLElement>('.aps-ol-item[data-file$="00-可跳转目录.md"] .aps-ol-lv')?.textContent ?? ""
    }));
    expect(info.rows).toEqual(["00-可跳转目录", "校訂說明", "目錄", "中國之舊史", "史學之界說", "論正統"]);
    expect(info.files).toEqual(["01-中國之舊史.md", "02-史學之界說.md", "03-論正統.md"]);
    expect(info.here).toBe("史學之界說");
    // 补出来的文件节点不显示 H1 级别
    expect(info.fileOnlyLevel).toBe("");
    await browser.saveScreenshot(`${SCREENSHOTS}/06b-整本书目录.png`);
    await browser.keys("Escape");
    await settle(200);
  });

  it("点别章标题：打开那个文件并跳到标题，PDF 跟到标题所在页", async () => {
    await browser.$(".aps-toolbar .aps-crumb").click();
    await browser.$(".aps-outline-pop .aps-ol-search").waitForDisplayed();
    await browser.$('//*[contains(@class,"aps-ol-item")][.//span[text()="論正統"]]').click();
    await browser.waitUntil(async () => browser.executeObsidian(({ app }) => {
      const controller = (app as any).plugins.plugins["pdf-md-diff"].controller;
      return controller.markdownView?.file?.path === "新史學/03-論正統.md";
    }), { timeoutMsg: "没有切到 03-論正統.md" });
    await settle(900);
    const state = await browser.executeObsidian(({ app }) => {
      const controller = (app as any).plugins.plugins["pdf-md-diff"].controller;
      const outline = controller.outlineStatus();
      return {
        file: controller.markdownView.file.path,
        current: outline.current,
        currentText: outline.headings[outline.current]?.text,
        page: controller.currentPage
      };
    });
    expect(state.file).toBe("新史學/03-論正統.md");
    expect(state.currentText).toBe("論正統");
    expect(await crumbsText()).toBe("論正統");
    // 第三章在 PDF 第 17 页起（物理页）
    expect(state.page).toBeGreaterThanOrEqual(17);
  });

  it("没有标题的 00-可跳转目录：目录里的文件节点可点，打开索引文件", async () => {
    await browser.executeObsidian(async ({ app }) => {
      await (app as any).plugins.plugins["pdf-md-diff"].controller.jumpToHeading(0);
    });
    await browser.waitUntil(async () => browser.executeObsidian(({ app }) => {
      const controller = (app as any).plugins.plugins["pdf-md-diff"].controller;
      return controller.markdownView?.file?.path === "新史學/00-可跳转目录.md";
    }), { timeoutMsg: "没有切到 00-可跳转目录.md" });
    await settle(400);
    const heading = await browser.executeObsidian(({ app }) => {
      const plugin = (app as any).plugins.plugins["pdf-md-diff"];
      const outline = plugin.controller.outlineStatus();
      return { flag: outline.headings[outline.current]?.fileOnly === true, text: outline.headings[outline.current]?.text };
    });
    expect(heading).toEqual({ flag: true, text: "00-可跳转目录" });
    expect(await crumbsText()).toBe("00-可跳转目录");
  });

  it("搜索命中行右侧标出所属文件，回车跳到那一章", async () => {
    await openBookFile(FILE("01-中國之舊史"));
    await browser.$(".aps-toolbar .aps-crumb").click();
    await browser.$(".aps-outline-pop .aps-ol-search").waitForDisplayed();
    await browser.keys(["論", "正"]);
    await settle(300);
    const found = await browser.execute(() => ({
      rows: [...document.querySelectorAll(".aps-ol-item")].map((item) => ({
        text: item.querySelector(".aps-ol-text")?.textContent ?? "",
        file: item.querySelector(".aps-ol-filetag")?.textContent ?? ""
      }))
    }));
    expect(found.rows).toEqual([{ text: "論正統", file: "03-論正統.md" }]);
    await browser.keys("Enter");
    await browser.waitUntil(async () => browser.executeObsidian(({ app }) => {
      const controller = (app as any).plugins.plugins["pdf-md-diff"].controller;
      return controller.markdownView?.file?.path === "新史學/03-論正統.md";
    }), { timeoutMsg: "搜索回车没有跳到 03-論正統.md" });
    await settle(500);
    expect(await crumbsText()).toBe("論正統");
  });
});