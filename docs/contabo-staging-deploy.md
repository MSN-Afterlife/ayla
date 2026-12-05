# Deploy da Ayla staging na Contabo

O GitHub não abre mais SSH para deploy de staging. A cada cinco minutos a Contabo
verifica o SHA atual de `develop` e só prepara a release se o workflow
`Staging CI (Contabo)` tiver concluído com sucesso para esse mesmo push no
repositório de origem. Pull requests e commits sem CI verde não viram release.

O script em `scripts/contabo-ayla-staging-pull.sh` é instalado localmente como
`/usr/local/sbin/contabo-ayla-staging-pull`, chamado por
`contabo-ayla-staging-pull.timer`. Não é um runner self-hosted. O workflow não
possui chave SSH, não grava segredos e não altera a produção.

O helper local de Compose fornece a configuração confiável de staging. O
deploy mantém volumes, env, portas e a instância Lavalink do staging, usa
o lock do monitor de configuração e só recria bot e site-api. Health checks
e comparação com o estado anterior precedem a confirmação. Se a ativação
falhar, restaura as imagens em uso e guarda o SHA que falhou para não repetir.

Operação: `systemctl status contabo-ayla-staging-pull.timer`;
`journalctl -u contabo-ayla-staging-pull.service`;
`sudo /usr/local/sbin/contabo-ayla-staging-pull --dry-run`. Para pausar,
`sudo systemctl disable --now contabo-ayla-staging-pull.timer`.
Não mude manualmente o compose de produção para testar staging.
