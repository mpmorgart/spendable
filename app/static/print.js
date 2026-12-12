// Printable reports: the print button (inline handlers aren't allowed by the CSP).
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-print]')) window.print();
});
