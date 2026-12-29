project('eta-right-click', 'c',
  version: '1.0.0',
  meson_version: '>= 0.50.0',
  default_options: ['prefix=/usr'],
)

subdir('po')

executable(
    'eta-click',
    'src/click.c',
    dependencies: dependency('threads'),
    install: true,
    install_dir: get_option('bindir')
)

app_dir = get_option('prefix') / 'share/eta/eta-right-click'

install_data(
    'src/main.py',
    'src/util.py',
    'src/netlink.py',
    'src/device_select.py',
    'src/gesture.py',
    'src/config.py',
    'src/layout.py',
    'src/ignore-classes.list',
    install_dir: app_dir
)

install_data(
    'src/gui/main.py',
    install_dir: app_dir / 'gui',
    install_mode: 'rwxr-xr-x'
)

install_data(
    'agent/x11.py',
    'agent/gnome_wayland.py',
    install_dir: app_dir / 'agent'
)

install_data(
    'data/agent-launch.sh',
    install_dir: app_dir,
    install_mode: 'rwxr-xr-x'
)

install_data(
    'data/eta-right-click-agent.desktop',
    install_dir: '/etc/xdg/autostart'
)

install_data(
    'data/gnome-shell/eta-right-click@local/metadata.json',
    'data/gnome-shell/eta-right-click@local/extension.js',
    install_dir: get_option('prefix') / 'share/gnome-shell/extensions/eta-right-click@local'
)

install_data(
    'data/default.conf',
    install_dir: app_dir
)

install_data(
    'data/eta-right-click-settings.desktop',
    install_dir: get_option('prefix') / 'share/applications'
)

install_data(
    'data/xinitrc.sh',
    install_dir: '/etc/X11/Xsession.d/',
    rename: '99eta-right-click'
)

install_data(
    'data/tr.org.pardus.eta-right-click.policy',
    install_dir: get_option('prefix') / 'share/polkit-1/actions'
)

install_data(
    'data/eta-right-click-settings.svg',
    install_dir: get_option('prefix') / 'share/icons/hicolor/scalable/apps'
)

install_data(
    'data/eta-right-click.systemd',
    install_dir: get_option('prefix') / 'lib/systemd/system',
    rename: 'eta-right-click.service'
)

install_data(
    'data/eta-click.systemd',
    install_dir: get_option('prefix') / 'lib/systemd/system',
    rename: 'eta-click.service'
)

install_data(
    'data/eta-right-click.tmpfiles',
    install_dir: get_option('prefix') / 'lib/tmpfiles.d',
    rename: 'eta-right-click.conf'
)

meson.add_install_script(
    'sh',
    meson.current_source_dir() / 'data/install-config.sh',
    app_dir / 'default.conf',
    '/etc/pardus/eta-right-click.conf'
)
