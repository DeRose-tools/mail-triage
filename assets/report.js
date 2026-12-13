"use strict";
const search = document.getElementById("search");
const statusFilter = document.getElementById("status");
const review = document.getElementById("review");
const groups = Array.from(document.querySelectorAll(".priority-group"));
const cards = Array.from(document.querySelectorAll(".thread"));
const searchable = new Map(cards.map(card => [card, card.textContent.toLocaleLowerCase()]));
function filter() {
  const query = search.value.trim().toLocaleLowerCase();
  let count = 0;
  for (const card of cards) {
    const show = (!query || searchable.get(card).includes(query)) &&
      (!statusFilter.value || card.dataset.status === statusFilter.value) &&
      (!review.checked || card.dataset.review === "true");
    card.hidden = !show;
    if (show) count++;
  }
  for (const group of groups) {
    const members = Array.from(group.querySelectorAll(".thread"));
    group.hidden = members.length > 0 && members.every(card => card.hidden);
  }
  document.getElementById("matches").textContent = count + " threads shown";
  document.getElementById("noMatches").hidden = count !== 0 || cards.length === 0;
}
search.addEventListener("input", filter);
statusFilter.addEventListener("change", filter);
review.addEventListener("change", filter);
document.getElementById("reset").addEventListener("click", () => {
  search.value = ""; statusFilter.value = ""; review.checked = false; filter();
});
document.getElementById("print").addEventListener("click", () => window.print());
