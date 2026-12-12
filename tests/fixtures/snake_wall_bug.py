import sys

import pygame

W, H, CELL = 200, 200, 20


def main():
    pygame.init()
    screen = pygame.display.set_mode((W, H))
    clock = pygame.time.Clock()
    snake = [(100, 100)]
    direction = (0, 0)
    score = 0
    game_over = False
    while True:
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                pygame.quit()
                sys.exit()
            if event.type == pygame.KEYDOWN and event.key == pygame.K_RIGHT:
                direction = (CELL, 0)
        head = ((snake[0][0] + direction[0]) % W, (snake[0][1] + direction[1]) % H)   # bug: wraps through walls
        snake = [head] + snake[:-1]
        screen.fill((0, 0, 0))
        pygame.display.flip()
        clock.tick(10)


if __name__ == "__main__":
    main()
