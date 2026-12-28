import { describe, it, expect } from "vitest";
import { render } from "@testing-library/react";
import { LoadingMessage } from "@/components/chat/LoadingMessage";

describe("LoadingMessage", () => {
  it("renders a plain status line for url_fetch (not the search widget)", () => {
    const { container } = render(
      <LoadingMessage searchStatus={{ stage: "url_fetch", message: "Reading webpage…" }} />,
    );
    expect(container.textContent).toContain("Reading webpage…");
    expect(container.textContent).not.toContain("Searching");
  });

  it("renders the searching widget for the search stage", () => {
    const { container } = render(
      <LoadingMessage searchStatus={{ stage: "search", message: "Searching the web…" }} />,
    );
    expect(container.textContent).toContain("Searching…");
  });
});
