// Chainlit shows its own /chat/login page, without a form, when a player signs out from its
// menu or their session ends. Send them to our sign-in page instead.
(() => {
  function check() {
    if (location.pathname.endsWith("/chat/login")) location.replace("/signin?next=/chat");
  }
  for (const name of ["pushState", "replaceState"]) {
    const original = history[name];
    history[name] = function (...args) {
      const result = original.apply(this, args);
      check();
      return result;
    };
  }
  window.addEventListener("popstate", check);
  check();
})();
