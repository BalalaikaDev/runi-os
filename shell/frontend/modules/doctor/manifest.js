/* Graph Doctor module — registers with Shell */
Shell.register({
    id:    'doctor',
    label: 'Graph Doctor',
    icon:  '🩺',
    kind:  'native',
    description: 'Read-only health checks on the investigation graph',

    async mount(root) {
        if (!window.DoctorView) {
            await new Promise((resolve, reject) => {
                const s = document.createElement('script');
                s.src = '/modules/doctor/view.js';
                s.onload  = resolve;
                s.onerror = reject;
                document.head.appendChild(s);
            });
        }
        await window.DoctorView.mount(root);
    },

    async unmount() {
        if (window.DoctorView) window.DoctorView.unmount();
    },

    palette: [
        { icon: '🩺', label: 'Open Graph Doctor',
          action: () => Shell.switch('doctor') },
        { icon: '🩺', label: 'Graph Doctor — run all checks',
          action: async () => {
              await Shell.switch('doctor');
              document.getElementById('doctor-run-btn')?.click();
          } },
    ],
});
