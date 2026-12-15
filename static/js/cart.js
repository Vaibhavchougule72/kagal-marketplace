
document.querySelectorAll('.offer-progress-fill').forEach(bar => {
    const width = parseFloat(bar.dataset.width) || 0;
    bar.style.width = `${Math.min(100, Math.max(0, width))}%`;
});