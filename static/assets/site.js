// notatnik-it: kopiowanie kodu, filtr tagów, podświetlanie bieżącej sekcji w spisie treści.

document.querySelectorAll(".code .copy").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const code = btn.closest(".code").querySelector("code").innerText;
    try {
      await navigator.clipboard.writeText(code);
      btn.textContent = "Skopiowano";
      btn.classList.add("is-done");
    } catch {
      btn.textContent = "Błąd";
    }
    setTimeout(() => { btn.textContent = "Kopiuj"; btn.classList.remove("is-done"); }, 1500);
  });
});

const filters = document.querySelectorAll(".filter");
filters.forEach((f) => {
  f.addEventListener("click", () => {
    const tag = f.dataset.tag;
    filters.forEach((x) => x.classList.toggle("is-active", x === f));
    document.querySelectorAll(".card").forEach((card) => {
      card.hidden = tag !== "" && !card.dataset.tags.split(" ").includes(tag);
    });
  });
});

const tocLinks = [...document.querySelectorAll(".toc a")];
if (tocLinks.length) {
  const headings = tocLinks.map((a) => document.getElementById(a.hash.slice(1)));
  let ticking = false;
  const update = () => {
    ticking = false;
    // bieżąca sekcja = ostatni nagłówek, który minął górną krawędź (pod paskiem)
    let current = -1;
    headings.forEach((h, i) => { if (h && h.getBoundingClientRect().top < 120) current = i; });
    tocLinks.forEach((a, i) => a.classList.toggle("is-current", i === current));
  };
  addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(update); } }, { passive: true });
  update();
}
