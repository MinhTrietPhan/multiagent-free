import pygame
import random
import sys
import math
import os

pygame.init()

WIDTH, HEIGHT = 700, 500
BLOCK_SIZE = 20

BG_COLOR = (15, 15, 25)
GRID_COLOR = (25, 25, 40)
WHITE = (255, 255, 255)
RED = (255, 60, 60)
GREEN_HEAD = (50, 230, 120)
GREEN_BODY = (30, 180, 90)
OBSTACLE_COLOR = (80, 80, 110)
OBSTACLE_TOP = (120, 120, 160)
ACCENT_COLOR = (0, 220, 255)

screen = pygame.display.set_mode((WIDTH, HEIGHT))
pygame.display.set_caption('Snake Ultimate - Unity Style')

clock = pygame.time.Clock()
base_speed = 12

font_title = pygame.font.SysFont("bahnschrift", 45, bold=True)
font_style = pygame.font.SysFont("bahnschrift", 22)
score_font = pygame.font.SysFont("comicsansms", 22)

HIGH_SCORE_FILE = "highscore.txt"

def load_high_score():
    if os.path.exists(HIGH_SCORE_FILE):
        try:
            with open(HIGH_SCORE_FILE, "r") as f:
                return int(f.read().strip())
        except:
            return 0
    return 0

def save_high_score(score):
    try:
        with open(HIGH_SCORE_FILE, "w") as f:
            f.write(str(score))
    except:
        pass

class Particle:
    def __init__(self, x, y, color):
        self.x = x
        self.y = y
        self.color = color
        angle = random.uniform(0, 2 * math.pi)
        speed = random.uniform(2, 6)
        self.vx = math.cos(angle) * speed
        self.vy = math.sin(angle) * speed
        self.life = 255
        self.decay = random.uniform(10, 20)

    def update(self):
        self.x += self.vx
        self.y += self.vy
        self.life -= self.decay

    def draw(self, surf):
        if self.life > 0:
            s = pygame.Surface((4, 4), pygame.SRCALPHA)
            c = (*self.color, max(0, int(self.life)))
            pygame.draw.circle(s, c, (2, 2), 2)
            surf.blit(s, (int(self.x), int(self.y)))

def game_loop():
    high_score = load_high_score()
    
    while True:
        game_state = "MENU"
        x = WIDTH / 2
        y = HEIGHT / 2
        x_change = 0
        y_change = 0
        snake_list = []
        length_of_snake = 1
        
        obstacles = []
        for _ in range(6):
            while True:
                ox = random.randrange(BLOCK_SIZE * 2, WIDTH - BLOCK_SIZE * 2 + 1, BLOCK_SIZE)
                oy = random.randrange(BLOCK_SIZE * 2, HEIGHT - BLOCK_SIZE * 2 + 1, BLOCK_SIZE)
                if (ox, oy) not in obstacles and not (abs(ox - x) < BLOCK_SIZE * 4 and abs(oy - y) < BLOCK_SIZE * 4):
                    obstacles.append((ox, oy))
                    break
                    
        while True:
            foodx = random.randrange(0, WIDTH, BLOCK_SIZE)
            foody = random.randrange(0, HEIGHT, BLOCK_SIZE)
            if (foodx, foody) not in obstacles and (foodx, foody) != (WIDTH // 2, HEIGHT // 2):
                break
                
        particles = []
        running_game = True
        
        while running_game:
            screen.fill(BG_COLOR)
            
            for gx in range(0, WIDTH, BLOCK_SIZE):
                pygame.draw.line(screen, GRID_COLOR, (gx, 0), (gx, HEIGHT), 1)
            for gy in range(0, HEIGHT, BLOCK_SIZE):
                pygame.draw.line(screen, GRID_COLOR, (0, gy), (WIDTH, gy), 1)
                
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    pygame.quit()
                    sys.exit()
                elif event.type == pygame.KEYDOWN:
                    if game_state == "MENU":
                        if event.key == pygame.K_RETURN or event.key == pygame.K_SPACE:
                            game_state = "PLAYING"
                            x_change = BLOCK_SIZE
                            y_change = 0
                        elif event.key == pygame.K_q:
                            pygame.quit()
                            sys.exit()
                    elif game_state == "PLAYING":
                        if event.key == pygame.K_LEFT and x_change == 0:
                            x_change = -BLOCK_SIZE
                            y_change = 0
                        elif event.key == pygame.K_RIGHT and x_change == 0:
                            x_change = BLOCK_SIZE
                            y_change = 0
                        elif event.key == pygame.K_UP and y_change == 0:
                            y_change = -BLOCK_SIZE
                            x_change = 0
                        elif event.key == pygame.K_DOWN and y_change == 0:
                            y_change = BLOCK_SIZE
                            x_change = 0
                        elif event.key == pygame.K_p:
                            game_state = "PAUSED"
                    elif game_state == "PAUSED":
                        if event.key == pygame.K_p:
                            game_state = "PLAYING"
                        elif event.key == pygame.K_q:
                            pygame.quit()
                            sys.exit()
                    elif game_state == "GAME_OVER":
                        if event.key == pygame.K_c:
                            x = WIDTH / 2
                            y = HEIGHT / 2
                            x_change = BLOCK_SIZE
                            y_change = 0
                            snake_list = []
                            length_of_snake = 1
                            obstacles = []
                            for _ in range(6):
                                while True:
                                    ox = random.randrange(BLOCK_SIZE * 2, WIDTH - BLOCK_SIZE * 2 + 1, BLOCK_SIZE)
                                    oy = random.randrange(BLOCK_SIZE * 2, HEIGHT - BLOCK_SIZE * 2 + 1, BLOCK_SIZE)
                                    if (ox, oy) not in obstacles and not (abs(ox - x) < BLOCK_SIZE * 4 and abs(oy - y) < BLOCK_SIZE * 4):
                                        obstacles.append((ox, oy))
                                        break
                            while True:
                                foodx = random.randrange(0, WIDTH, BLOCK_SIZE)
                                foody = random.randrange(0, HEIGHT, BLOCK_SIZE)
                                if (foodx, foody) not in obstacles and (foodx, foody) != (WIDTH // 2, HEIGHT // 2):
                                    break
                            particles = []
                            game_state = "PLAYING"
                        elif event.key == pygame.K_q:
                            pygame.quit()
                            sys.exit()
                            
            if game_state == "PLAYING":
                if x >= WIDTH or x < 0 or y >= HEIGHT or y < 0:
                    game_state = "GAME_OVER"
                for obs in obstacles:
                    if x == obs[0] and y == obs[1]:
                        game_state = "GAME_OVER"
                        
                x += x_change
                y += y_change
                
                current_score = length_of_snake - 1
                if current_score > high_score:
                    high_score = current_score
                    save_high_score(high_score)
                    
                snake_head = [x, y]
                snake_list.append(snake_head)
                if len(snake_list) > length_of_snake:
                    del snake_list[0]
                    
                for x_y in snake_list[:-1]:
                    if x_y == snake_head:
                        game_state = "GAME_OVER"
                        
                if x == foodx and y == foody:
                    for _ in range(25):
                        particles.append(Particle(foodx + BLOCK_SIZE//2, foody + BLOCK_SIZE//2, RED))
                    while True:
                        foodx = random.randrange(0, WIDTH, BLOCK_SIZE)
                        foody = random.randrange(0, HEIGHT, BLOCK_SIZE)
                        if (foodx, foody) not in obstacles and [foodx, foody] not in snake_list:
                            break
                    length_of_snake += 1
            
            for obs in obstacles:
                pygame.draw.rect(screen, OBSTACLE_COLOR, [obs[0], obs[1], BLOCK_SIZE, BLOCK_SIZE], border_radius=6)
                pygame.draw.rect(screen, OBSTACLE_TOP, [obs[0] + 3, obs[1] + 3, BLOCK_SIZE - 6, BLOCK_SIZE - 6], border_radius=4)
                
            pulse = math.sin(pygame.time.get_ticks() * 0.012) * 3
            food_radius = int(BLOCK_SIZE // 2 - 2 + pulse * 0.4)
            pygame.draw.circle(screen, (255, 100, 100, 120), [foodx + BLOCK_SIZE // 2, foody + BLOCK_SIZE // 2], int(BLOCK_SIZE // 2 + 6 + pulse))
            pygame.draw.circle(screen, RED, [foodx + BLOCK_SIZE // 2, foody + BLOCK_SIZE // 2], max(4, food_radius))
            pygame.draw.circle(screen, (255, 220, 220), [foodx + BLOCK_SIZE // 2 - 3, foody + BLOCK_SIZE // 2 - 3], 3)
            
            for p in particles[:]:
                p.update()
                p.draw(screen)
                if p.life <= 0:
                    particles.remove(p)
                    
            for i, block in enumerate(snake_list):
                is_head = (i == len(snake_list) - 1)
                color = GREEN_HEAD if is_head else GREEN_BODY
                pygame.draw.rect(screen, color, [block[0] + 1, block[1] + 1, BLOCK_SIZE - 2, BLOCK_SIZE - 2], border_radius=4)
                if is_head:
                    pygame.draw.circle(screen, WHITE, [block[0] + 6, block[1] + 6], 3)
                    pygame.draw.circle(screen, WHITE, [block[0] + 14, block[1] + 6], 3)
            
            score_surf = score_font.render(f"Score: {length_of_snake - 1}  High: {high_score}", True, WHITE)
            screen.blit(score_surf, (15, 15))
            
            if game_state == "MENU":
                overlay = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
                overlay.fill((15, 15, 25, 220))
                screen.blit(overlay, (0, 0))
                
                title = font_title.render("SNAKE ULTIMATE", True, ACCENT_COLOR)
                prompt = font_style.render("Press SPACE or ENTER to Play", True, WHITE)
                quit_prompt = font_style.render("Press Q to Quit", True, (180, 180, 180))
                
                screen.blit(title, (WIDTH//2 - title.get_width()//2, HEIGHT//2 - 70))
                screen.blit(prompt, (WIDTH//2 - prompt.get_width()//2, HEIGHT//2 + 10))
                screen.blit(quit_prompt, (WIDTH//2 - quit_prompt.get_width()//2, HEIGHT//2 + 50))
                
            elif game_state == "PAUSED":
                overlay = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
                overlay.fill((15, 15, 25, 180))
                screen.blit(overlay, (0, 0))
                
                paused_surf = font_title.render("PAUSED", True, WHITE)
                resume_prompt = font_style.render("Press P to Resume", True, ACCENT_COLOR)
                screen.blit(paused_surf, (WIDTH//2 - paused_surf.get_width()//2, HEIGHT//2 - 40))
                screen.blit(resume_prompt, (WIDTH//2 - resume_prompt.get_width()//2, HEIGHT//2 + 20))
                
            elif game_state == "GAME_OVER":
                overlay = pygame.Surface((WIDTH, HEIGHT), pygame.SRCALPHA)
                overlay.fill((15, 15, 25, 200))
                screen.blit(overlay, (0, 0))
                
                go_surf = font_title.render("GAME OVER", True, RED)
                final_score = font_style.render(f"Final Score: {length_of_snake - 1}", True, WHITE)
                restart_prompt = font_style.render("Press C to Play Again or Q to Quit", True, ACCENT_COLOR)
                
                screen.blit(go_surf, (WIDTH//2 - go_surf.get_width()//2, HEIGHT//2 - 60))
                screen.blit(final_score, (WIDTH//2 - final_score.get_width()//2, HEIGHT//2 - 10))
                screen.blit(restart_prompt, (WIDTH//2 - restart_prompt.get_width()//2, HEIGHT//2 + 30))
                
            pygame.display.flip()
            clock.tick(base_speed)

if __name__ == '__main__':
    game_loop()
