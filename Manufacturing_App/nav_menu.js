// Closes the "Pages" dropdown (see nav.py) when you click anywhere outside
// it, press Escape, or pick a page. Dash loads every .js file in assets/
// automatically, so nothing needs to be imported.
(function () {
  function closeMenus(except) {
    document.querySelectorAll("details.nav-menu[open]").forEach(function (d) {
      if (d !== except) d.removeAttribute("open");
    });
  }

  document.addEventListener("click", function (e) {
    var menu = e.target.closest ? e.target.closest("details.nav-menu") : null;
    if (!menu) {
      closeMenus(null);                       // click outside any menu
    } else if (e.target.closest("a")) {
      closeMenus(null);                       // picked a page
    }
  });

  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeMenus(null);
  });
})();
