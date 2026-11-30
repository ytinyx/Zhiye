from pathlib import Path

if __name__ == '__main__':
    file = Path('D:\\pycharmworkspace\\app\\doc\\123.txt')
    file.rename(file.with_stem('456'))
    print(file)
