"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

const PAGES = [
  ["/", "Overview"],
  ["/briefings", "Briefings"],
  ["/intelligence", "Intelligence"],
  ["/peers", "Peers"],
  ["/hypotheses", "Hypotheses"],
  ["/coverage", "Coverage"],
  ["/guide", "Guide"],
];

export function MainNav({ own }: { own: boolean }) {
  const path = usePathname();
  // Only the owner's own copy has companies to add.
  const pages = own ? [PAGES[0], ["/companies", "Companies"], ...PAGES.slice(1)] : PAGES;
  return (
    <nav aria-label="Main" className="-mx-2 flex overflow-x-auto pr-6 [mask-image:linear-gradient(to_right,black_calc(100%-2rem),transparent)] [scrollbar-width:none] text-sm sm:-mx-3 sm:pr-0 sm:[mask-image:none]">
      {pages.map(([href, name]) => {
        const current = href === "/" ? path === "/" : path.startsWith(href);
        return (
          <Link
            key={href}
            href={href}
            aria-current={current ? "page" : undefined}
            className={cn(
              "rounded-md px-2 py-1.5 whitespace-nowrap transition-colors sm:px-3 hover:text-ink-foreground",
              current ? "bg-ink-foreground/12 font-medium text-ink-foreground" : "text-ink-muted",
            )}
          >
            {name}
          </Link>
        );
      })}
    </nav>
  );
}

/** Links to the parts of a long page. The part being read is marked. */
export function SectionNav({
  label,
  sections,
  vertical = false,
}: {
  label: string;
  sections: [id: string, title: string][];
  vertical?: boolean;
}) {
  const [current, setCurrent] = useState(sections[0]?.[0]);
  const nav = useRef<HTMLElement>(null);
  const ids = sections.map(([id]) => id).join(" ");
  useEffect(() => {
    // The last part that starts above the upper third of the window; at the end, the last one.
    const mark = () => {
      const all = ids.split(" ");
      const page = document.documentElement;
      const atEnd = page.scrollTop > 0 && page.scrollTop + innerHeight >= page.scrollHeight - 2;
      const started = all.filter(
        (id) => (document.getElementById(id)?.getBoundingClientRect().top ?? 1e9) < innerHeight / 3,
      );
      setCurrent((atEnd ? all : started).at(-1) ?? all[0]);
    };
    mark();
    addEventListener("scroll", mark, { passive: true });
    return () => removeEventListener("scroll", mark);
  }, [ids]);
  useEffect(() => {
    // In a row that scrolls, keep the marked link in sight.
    const link = nav.current?.querySelector<HTMLElement>("[aria-current]");
    if (link) nav.current?.scrollTo({ left: link.offsetLeft - 48 });
  }, [current]);
  return (
    <nav
      ref={nav}
      aria-label={label}
      className={cn("relative flex text-sm", vertical ? "flex-col gap-0.5" : "-mx-2.5 overflow-x-auto [scrollbar-width:none] py-2")}
    >
      {sections.map(([id, title]) => (
        <a
          key={id}
          href={`#${id}`}
          aria-current={id === current ? "location" : undefined}
          className={cn(
            "rounded-md px-2.5 py-1.5 transition-colors hover:bg-accent",
            !vertical && "whitespace-nowrap",
            id === current ? "bg-accent font-medium" : "text-muted-foreground",
          )}
        >
          {title}
        </a>
      ))}
    </nav>
  );
}
