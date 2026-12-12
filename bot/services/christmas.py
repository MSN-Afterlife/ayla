"""Seed and presentation defaults for Christmas Live 2026."""
from .seasonal import SeasonalStore
from .seasonal_trees import SeasonalTrees
from .seasonal_social import SeasonalSocial
from .seasonal_admin import SeasonalAdmin
from .seasonal_mail import SeasonalMail
from .seasonal_secret_santa import SeasonalSecretSanta
from .seasonal_mural import MuralConfig
from .seasonal_trades import SeasonalTrades

CHRISTMAS = "christmas-live-2026"
CATALOG = (
    ("neve", "Floco de neve", "comum", "❄️", 30, None),
    ("laco", "Laço vermelho", "comum", "🎀", 35, None),
    ("bola", "Bola de vidro", "comum", "🔴", 35, None),
    ("sino", "Sininho", "comum", "🔔", 40, None),
    ("bengala", "Bengala doce", "comum", "🍬", 45, None),
    ("meia", "Meia de Natal", "comum", "🧦", 45, None),
    ("presente", "Caixa surpresa", "incomum", "🎁", 65, None),
    ("luz", "Pisca-pisca", "incomum", "💡", 70, None),
    ("luva", "Luva de neve", "incomum", "🧤", 75, None),
    ("boneco", "Boneco de neve", "incomum", "⛄", 80, None),
    ("biscoito", "Biscoito mordido", "incomum", "🍪", 85, None),
    ("nudge", "Chamou sua atenção!", "raro", "💬", 130, None),
    ("cd", "CD de hits 2009", "raro", "💿", 140, None),
    ("ampulheta", "Carregando conversa", "raro", "⌛", 145, None),
    ("rena", "Rena no modo ocupado", "raro", "🦌", 150, None),
    ("tela-azul", "Tela azul congelada", "raro", "🟦", 160, None),
    ("pinguim", "Pinguim no trenó", "épico", "🐧", 220, None),
    ("tubo", "Monitor de tubo", "épico", "📺", 240, None),
    ("disquete", "Disquete com neve", "épico", "💾", 255, None),
    ("globo", "Globo de neve", "épico", "🔮", 270, None),
    ("estrela", "Estrela aero", "lendário", "🌟", 370, 150),
    ("leek", "Alho-poró idol", "lendário", "🎤", 420, 100),
    ("aurora", "Aurora do Messenger", "lendário", "🌌", 450, 80),
    ("msn", "Mensageiros de cristal", "mítico", "💎", 650, 40),
    ("cometa", "Cometa do MSN", "mítico", "☄️", 700, 25),
)

def setup_christmas_store(settings):
    store = SeasonalStore(settings.seasonal_database_path, managed_shop=True)
    store.initialize()
    SeasonalTrees(store).initialize()
    SeasonalSocial(store).initialize()
    SeasonalAdmin(store).initialize()
    SeasonalMail(store).initialize()
    SeasonalSecretSanta(store).initialize()
    MuralConfig(store).initialize()
    SeasonalTrades(store).initialize()
    store.seed(CHRISTMAS, settings.christmas_start, settings.christmas_end, CATALOG, state="scheduled")
    return store
