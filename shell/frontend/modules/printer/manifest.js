Shell.register({
    id: 'printer',
    label: '3D Printer',
    icon: '🖨️',
    kind: 'native',
    description: 'Prusa MINI via PrusaLink: status, slice, print, job control',
    async mount(root) {
        if (!document.getElementById('printer-css')) {
            const l = document.createElement('link');
            l.id = 'printer-css'; l.rel = 'stylesheet';
            l.href = '/modules/printer/style.css';
            document.head.appendChild(l);
        }
        if (!window.PrinterView) {
            await new Promise((resolve, reject) => {
                const s = document.createElement('script');
                s.src = '/modules/printer/view.js';
                s.onload = resolve; s.onerror = reject;
                document.head.appendChild(s);
            });
        }
        await window.PrinterView.mount(root);
    },
    async unmount() {
        if (window.PrinterView) window.PrinterView.unmount();
    },
    palette: [
        { icon: '🖨️', label: 'Open 3D Printer', action: () => Shell.switch('printer') },
    ],
});
