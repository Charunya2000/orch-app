import os
import time
import psutil
import datetime
import threading
#import matplotlib.pyplot as plt
from threading import Thread

class MemoryTracker:
    """Memory monitor that constantly tracks memory usage in the background"""
    
    _instance = None
    _lock = threading.Lock()
    
    @classmethod
    def get_instance(cls):
        """Get or create the singleton instance of MemoryMonitor"""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance
    
    def __init__(self):
        self.pid = os.getpid()
        self.process = psutil.Process(self.pid)
        self.interval = 1.0  # Default sampling interval
        self.is_running = False
        self.memory_data = []
        self.timestamps = []
        self._last_saved_index = 0
        self.keep_recent_samples = 2000
        self.start_time = None
        self.tracker_thread = None
        self.print_interval = 0  # Default: don't print automatically

    def start(self, interval=1.0, print_interval=0):
        """
        Start constantly monitoring memory usage
        
        Args:
            interval: Sampling interval in seconds
            print_interval: How often to print stats (in seconds, 0 to disable)
        """
        if self.is_running:
            print("Memory monitoring is already running")
            return
            
        self.interval = interval
        self.print_interval = print_interval
        self.memory_data = []
        self.timestamps = []
        self._last_saved_index = 0
        self.is_running = True
        self.start_time = time.time()
        self.tracker_thread = Thread(target=self._track)
        self.tracker_thread.daemon = True
        self.tracker_thread.start()
        print(f"Started continuous memory monitoring (PID: {self.pid})")
        
    def stop(self):
        """Stop monitoring memory usage"""
        if not self.is_running:
            print("Memory monitoring is not running")
            return
            
        self.is_running = False
        if self.tracker_thread:
            self.tracker_thread.join(timeout=self.interval+0.1)
        print(f"Stopped memory monitoring after {time.time() - self.start_time:.1f} seconds")
        
    def start_with_autosave(self, interval=1.0, print_interval=0, save_interval=1, save_dir=None, keep_recent_samples=2000):
        """Start monitoring with periodic auto-save to CSV
        
        Args:
            interval: Sampling interval in seconds
            print_interval: How often to print stats (0 to disable)
            save_interval: How often to save to CSV (in seconds)
            save_dir: Directory to save files (None for current dir)
        """
        self.save_interval = save_interval
        self.save_dir = save_dir or '.'
        self.keep_recent_samples = keep_recent_samples
        self.last_save_time = time.time()
        # Use a constant filename rather than timestamped ones
        self.save_filename = os.path.join(self.save_dir, "memory_log.csv") 
        self.start(interval, print_interval)
    
    def _track(self):
        """Track memory usage at specified intervals"""
        last_print_time = 0
        while self.is_running:
            try:
                memory_mb = self.process.memory_info().rss / (1024 * 1024)
                elapsed_time = time.time() - self.start_time
                
                self.memory_data.append(memory_mb)
                self.timestamps.append(elapsed_time)
                
                # Print stats if print_interval is enabled
                if self.print_interval > 0 and (elapsed_time - last_print_time) >= self.print_interval:
                    self.print_stats()
                    last_print_time = elapsed_time
                
                # Auto-save if save_interval is enabled
                if hasattr(self, 'save_interval') and self.save_interval > 0:
                    current_time = time.time()
                    if (current_time - self.last_save_time) >= self.save_interval:
                        self.save_to_csv(self.save_filename)
                        self._trim_saved_samples()
                        self.last_save_time = current_time
                    
                time.sleep(self.interval)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                print(f"Process {self.pid} no longer exists or access denied")
                self.is_running = False
                break
    
    def save_to_csv(self, filename="memory_log.csv"):
        """Save current memory data to CSV file with actual timestamps"""
        # Use the provided filename parameter (the current code overwrites it)
        file_exists = os.path.isfile(filename)
        mode = 'a' if file_exists else 'w'
        
        with open(filename, mode) as f:
            # Write header only for new files
            if mode == 'w':
                f.write("Timestamp,Memory Usage (MB)\n")
            
            # Convert elapsed times to actual timestamps
            start_datetime = datetime.datetime.fromtimestamp(self.start_time)
            
            for i in range(self._last_saved_index, len(self.memory_data)):
                elapsed_seconds = self.timestamps[i]
                memory_mb = self.memory_data[i]
                # Calculate the actual timestamp for each data point
                actual_time = start_datetime + datetime.timedelta(seconds=elapsed_seconds)
                timestamp = actual_time.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]  # Format with milliseconds
                
                # Write the timestamp and memory usage
                f.write(f"{timestamp},{memory_mb:.2f}\n")

        self._last_saved_index = len(self.memory_data)
                
        return filename

    def _trim_saved_samples(self):
        """Trim already-saved samples to keep tracker memory bounded."""
        keep_count = getattr(self, 'keep_recent_samples', 0)
        if keep_count is None or keep_count <= 0:
            return

        total_samples = len(self.memory_data)
        removable = min(self._last_saved_index, max(0, total_samples - keep_count))

        if removable <= 0:
            return

        del self.memory_data[:removable]
        del self.timestamps[:removable]
        self._last_saved_index = max(0, self._last_saved_index - removable)
    
    # def plot(self, show=True, save_path=None):
    #     """Plot memory usage over time"""
    #     plt.figure(figsize=(10, 6))
    #     plt.plot(self.timestamps, self.memory_data)
    #     plt.title(f"Memory Usage (PID: {self.pid})")
    #     plt.xlabel("Elapsed Time (seconds)")
    #     plt.ylabel("Memory Usage (MB)")
    #     plt.grid(True)
        
    #     if save_path:
    #         plt.savefig(save_path)
    #         print(f"Memory plot saved to {save_path}")
        
    #     if show:
    #         plt.show()
            
    def get_current_memory(self):
        """Get the current memory usage in MB"""
        return self.process.memory_info().rss / (1024 * 1024)
    
    def get_stats(self):
        """Get memory usage statistics"""
        if not self.memory_data:
            return {
                "current": self.get_current_memory(),
                "samples": 0
            }
            
        return {
            "current": self.get_current_memory(),
            "min": min(self.memory_data),
            "max": max(self.memory_data),
            "avg": sum(self.memory_data) / len(self.memory_data),
            "samples": len(self.memory_data),
            "duration": self.timestamps[-1] if self.timestamps else 0
        }
    
    def print_stats(self):
        """Print memory usage statistics"""
        stats = self.get_stats()
        if stats["samples"] == 0:
            print(f"Current memory: {stats['current']:.2f} MB (no samples collected yet)")
            return
            
        print(f"Memory usage statistics:")
        print(f"  Current: {stats['current']:.2f} MB")
        print(f"  Min: {stats['min']:.2f} MB")
        print(f"  Max: {stats['max']:.2f} MB")
        print(f"  Avg: {stats['avg']:.2f} MB")
        print(f"  Samples: {stats['samples']}")
        print(f"  Duration: {stats['duration']:.1f} seconds")


# Convenience functions
def start_monitoring(interval=1.0, print_interval=0):
    """
    Start monitoring memory usage
    
    Args:
        interval: How often to sample memory (seconds)
        print_interval: How often to print stats (seconds, 0 to disable)
    """
    MemoryTracker.get_instance().start(interval=interval, print_interval=print_interval)
    
def stop_monitoring():
    """Stop monitoring memory usage"""
    MemoryTracker.get_instance().stop()

def save_memory_data(filename=None):
    """Save memory data to CSV"""
    return MemoryTracker.get_instance().save_to_csv(filename)

def plot_memory_usage(save_path=None, show=True):
    """Plot memory usage"""
    MemoryTracker.get_instance().plot(save_path=save_path, show=show)
    
def get_memory_stats():
    """Get memory usage statistics"""
    return MemoryTracker.get_instance().get_stats()
    
def print_memory_stats():
    """Print memory usage statistics"""
    MemoryTracker.get_instance().print_stats()
def run_with_memory_tracking(func, *args, interval=0.5, csv_path=None, **kwargs):
    """
    Run a function while tracking memory usage.
    """
    monitor = MemoryTracker.get_instance()
    monitor.start(interval=interval)
    
    try:
        result = func(*args, **kwargs)
        return result
    finally:
        monitor.print_stats()
        if csv_path:
            monitor.save_to_csv(csv_path)
        monitor.stop()

# if __name__ == "__main__":
#     # Example usage when run directly
#     start_monitoring(interval=0.5)
    
#     # Simulate some work
#     data = []
#     for i in range(10):
#         data.append([0] * 1000000)  # Allocate memory
#         print(f"Step {i+1}: Allocated memory")
#         time.sleep(1)
        
#     print_memory_stats()
#     plot_memory_usage(save_path="memory_usage_plot.png")
#     save_memory_data("memory_data.csv")
#     stop_monitoring()
