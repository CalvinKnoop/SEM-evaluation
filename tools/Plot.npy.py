import numpy as np
import matplotlib.pyplot as plt
import tkinter as tk
from tkinter import filedialog, messagebox


def choose_file():
    root = tk.Tk()
    root.withdraw()

    file_path = filedialog.askopenfilename(
        title="Wähle eine NPY- oder NPZ-Datei",
        filetypes=[
            ("NumPy files", "*.npy *.npz"),
            ("NPY files", "*.npy"),
            ("NPZ files", "*.npz"),
            ("All files", "*.*")
        ]
    )
    return file_path


def load_array(file_path):
    if file_path.endswith(".npz"):
        data = np.load(file_path, allow_pickle=True)
        print("Inhalt der NPZ-Datei:", data.files)

        if len(data.files) == 1:
            arr = data[data.files[0]]
            print(f"Nutze einziges Array aus NPZ: {data.files[0]}")
            return arr
        else:
            print("Mehrere Arrays gefunden. Verfügbare Namen:")
            for name in data.files:
                print(" -", name)

            key = input("Welches Array soll geplottet werden? ").strip()
            if key not in data.files:
                raise ValueError(f"'{key}' ist kein gültiger Schlüssel.")
            return data[key]

    elif file_path.endswith(".npy"):
        data = np.load(file_path, allow_pickle=True)

        # Fall 1: Cellpose _seg.npy -> Dictionary
        if isinstance(data, np.ndarray) and data.shape == ():
            obj = data.item()
            if isinstance(obj, dict):
                print("Dictionary erkannt. Verfügbare Keys:")
                for key in obj.keys():
                    print(" -", key)

                if "masks" in obj:
                    print("Nutze automatisch das Feld 'masks'.")
                    return obj["masks"]
                else:
                    key = input("Welcher Key soll geplottet werden? ").strip()
                    if key not in obj:
                        raise ValueError(f"'{key}' ist kein gültiger Key.")
                    return obj[key]

        # Fall 2: direktes Array
        return data

    else:
        raise ValueError("Nur .npy und .npz werden unterstützt.")


def plot_array(arr, title="NPY Plot"):
    print("Array-Typ:", type(arr))
    print("Shape:", getattr(arr, "shape", None))
    print("Dtype:", getattr(arr, "dtype", None))

    if not isinstance(arr, np.ndarray):
        arr = np.array(arr)

    if arr.ndim == 2:
        # Falls es wie eine Maskenmatrix aussieht -> farbig plotten
        if np.issubdtype(arr.dtype, np.integer) and np.max(arr) > 1:
            plt.figure(figsize=(8, 8))
            plt.imshow(arr, cmap="nipy_spectral")
            plt.colorbar(label="Label-ID")
            plt.title(title + " (Label-Matrix)")
            plt.axis("off")
            plt.tight_layout()
            plt.show()
        else:
            plt.figure(figsize=(8, 8))
            plt.imshow(arr, cmap="gray")
            plt.colorbar()
            plt.title(title + " (2D Array)")
            plt.axis("off")
            plt.tight_layout()
            plt.show()

    elif arr.ndim == 3:
        # z.B. RGB oder mehrere Kanäle
        plt.figure(figsize=(8, 8))

        if arr.shape[2] in [3, 4]:
            plt.imshow(arr)
            plt.title(title + " (RGB/RGBA)")
        else:
            # ersten Slice zeigen
            plt.imshow(arr[0], cmap="gray")
            plt.title(title + " (erstes Slice von 3D-Array)")

        plt.axis("off")
        plt.tight_layout()
        plt.show()

    else:
        raise ValueError(f"Array mit ndim={arr.ndim} kann nicht direkt geplottet werden.")


def main():
    try:
        file_path = choose_file()

        if not file_path:
            print("Keine Datei gewählt.")
            return

        print("Gewählte Datei:", file_path)

        arr = load_array(file_path)
        plot_array(arr, title=file_path)

    except Exception as e:
        print("Fehler:", e)
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("Fehler", str(e))
        except Exception:
            pass


if __name__ == "__main__":
    main()